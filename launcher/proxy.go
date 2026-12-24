package main

import (
	"bytes"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const substoreBootstrapScript = `<script>(function(){var localApi={current:"local",apis:[{name:"local",url:window.location.origin}]};localStorage.setItem("hostAPI",JSON.stringify(localApi));localStorage.setItem("backendConfigured","true");sessionStorage.removeItem("showMagicPathDialog");sessionStorage.removeItem("skippedConnectionCycle");})();</script><script src="/substore-helper.js"></script><script async type="module" crossorigin src="/substore/index.js"></script>`

var substoreAssetRe = regexp.MustCompile(`^/substore/(?:roboto-light|roboto-bold|jetbrainsmononl-regular|3x_static_iconfont|144x144|168x168|192x192|256x256|512x512|apple-touch-icon|favicon|json|uri)\.(?:woff2|woff|ttf|png|svg|ico)$`)

var substoreDirectFiles = map[string]string{
	"/substore/index.js":             "/index.js",
	"/substore/main.js":              "/main.js",
	"/substore/main.css":             "/main.css",
	"/substore/registerSW.js":        "/registerSW.js",
	"/substore/manifest.webmanifest": "/manifest.webmanifest",
}

func newPrefixReverseProxy(targetBase string, stripPrefix string, timeout time.Duration, mutateReq func(*http.Request), modifyResp func(*http.Response) error) (*httputil.ReverseProxy, error) {
	u, err := url.Parse(targetBase)
	if err != nil {
		return nil, err
	}
	rp := httputil.NewSingleHostReverseProxy(u)
	origDirector := rp.Director
	rp.Director = func(req *http.Request) {
		origHost := req.Host
		origScheme := "http"
		if req.TLS != nil {
			origScheme = "https"
		}
		origPath := req.URL.Path
		if stripPrefix != "" && strings.HasPrefix(origPath, stripPrefix) {
			trimmed := strings.TrimPrefix(origPath, stripPrefix)
			if trimmed == "" || !strings.HasPrefix(trimmed, "/") {
				trimmed = "/" + trimmed
			}
			req.URL.Path = trimmed
			req.URL.RawPath = ""
		}
		origDirector(req)
		req.Host = origHost
		req.Header.Set("X-Forwarded-Proto", origScheme)
		if mutateReq != nil {
			mutateReq(req)
		}
	}
	rp.Transport = &http.Transport{
		Proxy:                 nil, // never route loopback traffic through system HTTP proxy
		ResponseHeaderTimeout: timeout,
		IdleConnTimeout:       90 * time.Second,
		MaxIdleConns:          100,
		MaxIdleConnsPerHost:   32,
	}
	if modifyResp != nil {
		rp.ModifyResponse = modifyResp
	}
	rp.ErrorHandler = func(w http.ResponseWriter, r *http.Request, err error) {
		log.Printf("[proxy] %s %s -> %s error: %v", r.Method, r.URL.Path, targetBase, err)
		http.Error(w, "upstream service unavailable", http.StatusBadGateway)
	}
	return rp, nil
}

var substoreReplacer = strings.NewReplacer(
	`<script async type="module" crossorigin src="/index.js"></script>`, substoreBootstrapScript,
	`url(/`, `url(/substore/`,
	`href="/`, `href="/substore/`,
	`src="/`, `src="/substore/`,
	`"/api/`, `"/substore/api/`,
	`'/api/`, `'/substore/api/`,
	`"/share/`, `"/substore/share/`,
	`'/share/`, `'/substore/share/`,
	`"/download/`, `"/substore/download/`,
	`'/download/`, `'/substore/download/`,
	`"/manifest.webmanifest"`, `"/substore/manifest.webmanifest"`,
	`"/registerSW.js"`, `"/substore/registerSW.js"`,
	`"/index.js"`, `"/substore/index.js"`,
	`"/main.js"`, `"/substore/main.js"`,
	`"/main.css"`, `"/substore/main.css"`,
)

func rewriteSubstoreBody(data []byte) []byte {
	return []byte(substoreReplacer.Replace(string(data)))
}

func isSubstoreRewritableContentType(ct string) bool {
	ct = strings.ToLower(ct)
	return strings.Contains(ct, "text/html") || strings.Contains(ct, "javascript")
}

func newPanelHandler(cfg *Config) (http.Handler, error) {
	backendURL := fmt.Sprintf("http://127.0.0.1:%d", cfg.ControllerPort)
	syncURL := fmt.Sprintf("http://127.0.0.1:%d", cfg.SyncAPIPort)
	substoreURL := fmt.Sprintf("http://127.0.0.1:%d", cfg.SubStorePort)

	backendProxy, err := newPrefixReverseProxy(backendURL, "/backend", 0, func(req *http.Request) {
		req.Header.Set("Authorization", "Bearer "+cfg.ControllerSecret)
	}, nil)
	if err != nil {
		return nil, err
	}

	manageProxy, err := newPrefixReverseProxy(syncURL, "/manage-api", 10*time.Minute, nil, nil)
	if err != nil {
		return nil, err
	}

	substoreFlowProxy, err := newPrefixReverseProxy(syncURL, "/substore/api/sub/flow", 60*time.Second, func(req *http.Request) {
		req.URL.Path = "/substore-flow" + req.URL.Path
		req.URL.RawPath = ""
	}, nil)
	if err != nil {
		return nil, err
	}

	substoreDirectProxy, err := newPrefixReverseProxy(substoreURL, "/substore", 60*time.Second, nil, nil)
	if err != nil {
		return nil, err
	}

	substoreRewriteProxy, err := newPrefixReverseProxy(substoreURL, "/substore", 60*time.Second, func(req *http.Request) {
		req.Header.Del("Accept-Encoding")
	}, func(resp *http.Response) error {
		if resp.Header.Get("Content-Encoding") != "" {
			return nil
		}
		if !isSubstoreRewritableContentType(resp.Header.Get("Content-Type")) {
			return nil
		}
		body, err := io.ReadAll(resp.Body)
		resp.Body.Close()
		if err != nil {
			return err
		}
		rewritten := rewriteSubstoreBody(body)
		resp.Body = io.NopCloser(bytes.NewReader(rewritten))
		resp.ContentLength = int64(len(rewritten))
		resp.Header.Set("Content-Length", strconv.Itoa(len(rewritten)))
		return nil
	})
	if err != nil {
		return nil, err
	}

	helperClient := &http.Client{
		Timeout: 5 * time.Second,
		Transport: &http.Transport{
			Proxy: nil,
		},
	}

	staticRoot := filepath.Clean(cfg.UIDir)
	fileServer := http.FileServer(http.Dir(staticRoot))

	serveLocalHelper := func(w http.ResponseWriter, r *http.Request) {
		helperPath := filepath.Join(staticRoot, "substore-helper.js")
		data, err := os.ReadFile(helperPath)
		if err != nil {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/javascript; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(data)
	}

	serveSPA := func(w http.ResponseWriter, r *http.Request) {
		cleanPath := filepath.Clean(strings.TrimPrefix(r.URL.Path, "/"))
		if cleanPath == "." || cleanPath == "" {
			http.ServeFile(w, r, filepath.Join(staticRoot, "index.html"))
			return
		}
		fullPath := filepath.Join(staticRoot, cleanPath)
		rel, err := filepath.Rel(staticRoot, fullPath)
		if err != nil || strings.HasPrefix(rel, "..") {
			http.NotFound(w, r)
			return
		}
		info, err := os.Stat(fullPath)
		if err == nil && !info.IsDir() {
			fileServer.ServeHTTP(w, r)
			return
		}
		if err == nil && info.IsDir() {
			idx := filepath.Join(fullPath, "index.html")
			if _, idxErr := os.Stat(idx); idxErr == nil {
				http.ServeFile(w, r, idx)
				return
			}
		}
		http.ServeFile(w, r, filepath.Join(staticRoot, "index.html"))
	}

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := r.URL.Path
		switch {
		case p == "/setup" || p == "/setup/":
			http.Redirect(w, r, "/", http.StatusFound)
			return
		case p == "/substore-helper.js":
			resp, err := helperClient.Get(substoreURL + "/substore-helper.js")
			if err == nil {
				defer resp.Body.Close()
				if resp.StatusCode != http.StatusNotFound && resp.StatusCode < 500 {
					for k, vals := range resp.Header {
						if strings.EqualFold(k, "Content-Length") {
							continue
						}
						for _, v := range vals {
							w.Header().Add(k, v)
						}
					}
					w.Header().Set("Cache-Control", "no-store")
					w.WriteHeader(resp.StatusCode)
					_, _ = io.Copy(w, resp.Body)
					return
				}
			}
			serveLocalHelper(w, r)
			return
		case p == "/backend" || strings.HasPrefix(p, "/backend/"):
			backendProxy.ServeHTTP(w, r)
			return
		case p == "/manage-api" || strings.HasPrefix(p, "/manage-api/"):
			manageProxy.ServeHTTP(w, r)
			return
		case p == "/substore":
			http.Redirect(w, r, "/substore/", http.StatusFound)
			return
		case strings.HasPrefix(p, "/substore/api/sub/flow/"):
			substoreFlowProxy.ServeHTTP(w, r)
			return
		case strings.HasPrefix(p, "/substore/api/") || strings.HasPrefix(p, "/substore/download/") || strings.HasPrefix(p, "/substore/share/"):
			substoreDirectProxy.ServeHTTP(w, r)
			return
		case substoreDirectFiles[p] != "" || substoreAssetRe.MatchString(p):
			substoreDirectProxy.ServeHTTP(w, r)
			return
		case strings.HasPrefix(p, "/substore/"):
			substoreRewriteProxy.ServeHTTP(w, r)
			return
		default:
			serveSPA(w, r)
			return
		}
	}), nil
}
