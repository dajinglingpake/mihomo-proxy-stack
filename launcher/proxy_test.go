package main

import (
	"bufio"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func TestLoadConfigDefaultsToLoopback(t *testing.T) {
	tmp := t.TempDir()
	cfg := loadConfig(tmp)

	if cfg.ListenHost != "127.0.0.1" {
		t.Fatalf("expected ListenHost=127.0.0.1, got %q", cfg.ListenHost)
	}
	if cfg.AllowLAN {
		t.Fatalf("expected AllowLAN=false by default on loopback")
	}
	if cfg.BindAddress != "127.0.0.1" {
		t.Fatalf("expected BindAddress=127.0.0.1, got %q", cfg.BindAddress)
	}
	if cfg.PanelPort != 3001 || cfg.SubStorePort != 3002 || cfg.SyncAPIPort != 3010 || cfg.ControllerPort != 19090 {
		t.Fatalf("unexpected default ports: %+v", cfg)
	}
}

func TestLoadConfigSupportsLocalOverrideForLAN(t *testing.T) {
	tmp := t.TempDir()
	cfgDir := filepath.Join(tmp, "config")
	if err := os.MkdirAll(cfgDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cfgDir, "stack.env"), []byte("LISTEN_HOST=\"127.0.0.1\"\nCONTROLLER_SECRET=\"base-secret\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cfgDir, "stack.local.env"), []byte("LISTEN_HOST=\"0.0.0.0\"\nCONTROLLER_SECRET=\"override-secret\"\nPANEL_PORT=\"3301\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	cfg := loadConfig(tmp)
	if cfg.ListenHost != "0.0.0.0" || !cfg.AllowLAN || cfg.BindAddress != "*" {
		t.Fatalf("expected LAN mode, got host=%s allowLAN=%v bind=%s", cfg.ListenHost, cfg.AllowLAN, cfg.BindAddress)
	}
	if cfg.ControllerSecret != "override-secret" || cfg.PanelPort != 3301 {
		t.Fatalf("unexpected overrides: secret=%s port=%d", cfg.ControllerSecret, cfg.PanelPort)
	}
}

func TestPanelHandlerRoutesAndRewrites(t *testing.T) {
	tmp := t.TempDir()
	uiDir := filepath.Join(tmp, "ui")
	if err := os.MkdirAll(uiDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(uiDir, "index.html"), []byte("<html>MetaCubeXD</html>"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(uiDir, "substore-helper.js"), []byte("// local-helper"), 0o644); err != nil {
		t.Fatal(err)
	}

	var gotBackendAuth, gotBackendPath string
	backendSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotBackendAuth = r.Header.Get("Authorization")
		gotBackendPath = r.URL.Path
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	defer backendSrv.Close()

	var gotSyncPath string
	syncSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotSyncPath = r.URL.Path
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"sync":true}`))
	}))
	defer syncSrv.Close()

	substoreSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/substore-helper.js":
			_, _ = w.Write([]byte("<html>Sub-Store SPA fallback</html>"))
		case "/":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_, _ = w.Write([]byte(`<html><head><link href="/favicon.svg"><script async type="module" crossorigin src="/index.js"></script></head></html>`))
		case "/api/subs":
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"data":[]}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer substoreSrv.Close()

	portOf := func(raw string) int {
		parts := strings.Split(raw, ":")
		n, err := strconv.Atoi(parts[len(parts)-1])
		if err != nil {
			t.Fatal(err)
		}
		return n
	}

	cfg := &Config{
		RootDir:          tmp,
		UIDir:            uiDir,
		ControllerPort:   portOf(backendSrv.URL),
		ControllerSecret: "my-secret",
		SyncAPIPort:      portOf(syncSrv.URL),
		SubStorePort:     portOf(substoreSrv.URL),
	}
	handler, err := newPanelHandler(cfg)
	if err != nil {
		t.Fatal(err)
	}
	panelSrv := httptest.NewServer(handler)
	defer panelSrv.Close()

	// 1. /setup redirects to /
	noRedirect := &http.Client{CheckRedirect: func(req *http.Request, via []*http.Request) error {
		return http.ErrUseLastResponse
	}}
	resp, err := noRedirect.Get(panelSrv.URL + "/setup")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusFound || resp.Header.Get("Location") != "/" {
		t.Fatalf("expected /setup -> 302 /, got %d %q", resp.StatusCode, resp.Header.Get("Location"))
	}

	// 2. SPA fallback serves index.html
	resp, err = http.Get(panelSrv.URL + "/proxies")
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if !strings.Contains(string(body), "MetaCubeXD") {
		t.Fatalf("expected SPA index.html, got %q", string(body))
	}

	// 3. /backend/ injects Authorization header
	resp, err = http.Get(panelSrv.URL + "/backend/proxies")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if gotBackendAuth != "Bearer my-secret" || gotBackendPath != "/proxies" {
		t.Fatalf("unexpected backend request: auth=%q path=%q", gotBackendAuth, gotBackendPath)
	}

	// 4. /manage-api/ strips prefix
	resp, err = http.Get(panelSrv.URL + "/manage-api/status")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if gotSyncPath != "/status" {
		t.Fatalf("expected sync path /status, got %q", gotSyncPath)
	}

	// 5. /substore/api/sub/flow/ routes to sync /substore-flow/
	resp, err = http.Get(panelSrv.URL + "/substore/api/sub/flow/demo")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if gotSyncPath != "/substore-flow/demo" {
		t.Fatalf("expected flow path /substore-flow/demo, got %q", gotSyncPath)
	}

	// 6. /substore-helper.js must serve local JavaScript even if Sub-Store returns 200 HTML
	resp, err = http.Get(panelSrv.URL + "/substore-helper.js")
	if err != nil {
		t.Fatal(err)
	}
	body, _ = io.ReadAll(resp.Body)
	resp.Body.Close()
	if !strings.Contains(string(body), "local-helper") || !strings.Contains(resp.Header.Get("Content-Type"), "javascript") {
		t.Fatalf("expected local substore-helper.js fallback, got %q", string(body))
	}

	// 7. /substore/ rewrites HTML and injects bootstrap script
	resp, err = http.Get(panelSrv.URL + "/substore/")
	if err != nil {
		t.Fatal(err)
	}
	body, _ = io.ReadAll(resp.Body)
	resp.Body.Close()
	html := string(body)
	if !strings.Contains(html, `href="/substore/favicon.svg"`) || !strings.Contains(html, `src="/substore-helper.js"`) || !strings.Contains(html, `src="/substore/index.js"`) {
		t.Fatalf("unexpected rewritten substore HTML: %s", html)
	}
	if strings.Contains(html, `/substore/substore`) {
		t.Fatalf("double-rewritten substore path found: %s", html)
	}
}

func TestBackendWebSocketUpgradeProxy(t *testing.T) {
	tmp := t.TempDir()
	uiDir := filepath.Join(tmp, "ui")
	if err := os.MkdirAll(uiDir, 0o755); err != nil {
		t.Fatal(err)
	}

	wsBackend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/traffic" || r.Header.Get("Authorization") != "Bearer ws-secret" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		if !strings.EqualFold(r.Header.Get("Upgrade"), "websocket") {
			http.Error(w, "missing upgrade", http.StatusBadRequest)
			return
		}
		hj, ok := w.(http.Hijacker)
		if !ok {
			http.Error(w, "no hijack", http.StatusInternalServerError)
			return
		}
		conn, rw, err := hj.Hijack()
		if err != nil {
			return
		}
		defer conn.Close()
		_, _ = rw.WriteString("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
		_ = rw.Flush()
		line, err := rw.ReadString('\n')
		if err == nil {
			_, _ = rw.WriteString("echo:" + line)
			_ = rw.Flush()
		}
	}))
	defer wsBackend.Close()

	parts := strings.Split(wsBackend.URL, ":")
	port, _ := strconv.Atoi(parts[len(parts)-1])

	cfg := &Config{
		RootDir:          tmp,
		UIDir:            uiDir,
		ControllerPort:   port,
		ControllerSecret: "ws-secret",
		SyncAPIPort:      3010,
		SubStorePort:     3002,
	}
	handler, err := newPanelHandler(cfg)
	if err != nil {
		t.Fatal(err)
	}
	panelSrv := httptest.NewServer(handler)
	defer panelSrv.Close()

	conn, err := net.Dial("tcp", strings.TrimPrefix(panelSrv.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	_, _ = conn.Write([]byte("GET /backend/traffic HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"))
	br := bufio.NewReader(conn)
	status, err := br.ReadString('\n')
	if err != nil || !strings.Contains(status, "101") {
		t.Fatalf("expected 101 Switching Protocols, got %q (err=%v)", status, err)
	}
	for {
		h, err := br.ReadString('\n')
		if err != nil {
			t.Fatalf("failed reading upgrade headers: %v", err)
		}
		if h == "\r\n" {
			break
		}
	}
	_, _ = conn.Write([]byte("ping\n"))
	reply, err := br.ReadString('\n')
	if err != nil || reply != "echo:ping\n" {
		t.Fatalf("expected echo:ping, got %q (err=%v)", reply, err)
	}
}
