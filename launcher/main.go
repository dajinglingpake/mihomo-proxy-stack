package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"time"
)

func defaultExeDir() string {
	exe, err := os.Executable()
	if err != nil {
		return "."
	}
	return filepath.Dir(exe)
}

func main() {
	rootFlag := flag.String("root", "", "explicit stack root directory (disables auto-extract)")
	dataDirFlag := flag.String("data-dir", "", "override single-file extraction/data directory")
	noBrowser := flag.Bool("no-browser", false, "do not automatically open browser on startup")
	checkOnly := flag.Bool("check-config", false, "print resolved mode/config and exit")
	extractOnly := flag.Bool("extract-only", false, "extract embedded runtime (if single-file) and exit")
	flag.Parse()

	exePath, _ := os.Executable()
	exeDir := defaultExeDir()

	var (
		mode       = "portable"
		rootDir    = exeDir
		bundle     *bundleInfo
		bundleFile *os.File
		err        error
	)

	if *rootFlag != "" {
		mode = "explicit-root"
		rootDir = *rootFlag
	} else if isPortableDir(exeDir) {
		mode = "portable"
		rootDir = exeDir
	} else {
		bundle, bundleFile, err = readBundleInfo(exePath)
		if err != nil {
			showErrorDialog("Mihomo Stack 启动失败", fmt.Sprintf("读取内嵌运行包失败：%v", err))
			os.Exit(1)
		}
		if bundle != nil {
			mode = "single-file"
			rootDir = defaultDataDir()
			if *dataDirFlag != "" {
				rootDir = *dataDirFlag
			}
			defer bundleFile.Close()
		}
	}

	if *checkOnly {
		cfg := loadConfig(rootDir)
		sha := ""
		if bundle != nil {
			sha = bundle.SHA256
		}
		fmt.Printf("mode=%s\nroot=%s\nbundle_sha256=%s\npanel=%s\nlisten=%s\ncontroller=127.0.0.1:%d\nsubstore=127.0.0.1:%d\nsubstore_backend=127.0.0.1:%d\nsync=127.0.0.1:%d\nmixed=%d\nallow_lan=%v\nbind=%s\n",
			mode, cfg.RootDir, sha, cfg.PanelURL(), cfg.PanelAddr(),
			cfg.ControllerPort, cfg.SubStorePort, cfg.SubStoreBackPort, cfg.SyncAPIPort,
			cfg.MixedPort, cfg.AllowLAN, cfg.BindAddress)
		return
	}

	if *extractOnly {
		if bundle == nil {
			fmt.Println("mode=" + mode + " (no embedded bundle to extract)")
			return
		}
		extracted, err := ensureBundleExtracted(bundle, bundleFile, rootDir, nil)
		if err != nil {
			fmt.Fprintf(os.Stderr, "extract failed: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("mode=%s root=%s extracted=%v sha256=%s\n", mode, rootDir, extracted, bundle.SHA256)
		return
	}

	mutex, ok := acquireSingleInstance()
	if !ok {
		if !*noBrowser {
			openBrowser(loadConfig(rootDir).PanelURL())
		}
		return
	}
	defer releaseSingleInstance(mutex)

	_ = os.MkdirAll(filepath.Join(rootDir, "logs"), 0o755)
	launcherLogPath := filepath.Join(rootDir, "logs", "launcher.log")
	if lf, err := os.OpenFile(launcherLogPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644); err == nil {
		log.SetOutput(lf)
		defer lf.Close()
	}

	log.Printf("[launcher] starting Mihomo Stack (mode=%s, root=%s)", mode, rootDir)

	var (
		mu       sync.RWMutex
		cfg      = loadConfig(rootDir)
		sup      *Supervisor
		server   *http.Server
		stopping atomic.Bool
	)

	getCfg := func() *Config {
		mu.RLock()
		defer mu.RUnlock()
		return cfg
	}

	shutdown := func() {
		if !stopping.CompareAndSwap(false, true) {
			return
		}
		log.Printf("[launcher] shutting down...")
		mu.RLock()
		s := server
		sp := sup
		mu.RUnlock()
		if s != nil {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			_ = s.Shutdown(ctx)
			cancel()
		}
		if sp != nil {
			sp.StopAll()
		}
		log.Printf("[launcher] shutdown complete")
	}

	onReady := func() {
		if bundle != nil {
			if bundleNeedsExtract(bundle, rootDir) {
				log.Printf("[launcher] extracting embedded bundle sha256=%s into %s", bundle.SHA256, rootDir)
				updateTrayTooltip(
					"Mihomo Stack（正在初始化运行时...）",
					"Mihomo Stack",
					"正在释放/更新运行组件，请稍候几秒...",
				)
				extracted, err := ensureBundleExtracted(bundle, bundleFile, rootDir, stopping.Load)
				if err != nil {
					if stopping.Load() {
						log.Printf("[launcher] extraction cancelled during exit")
						return
					}
					msg := fmt.Sprintf("释放运行组件失败：%v", err)
					log.Printf("[launcher] %s", msg)
					showErrorDialog("Mihomo Stack 启动失败", msg)
					requestTrayQuit()
					return
				}
				log.Printf("[launcher] bundle ready (extracted=%v)", extracted)
			} else {
				log.Printf("[launcher] reusing extracted bundle sha256=%s", bundle.SHA256)
			}
		}

		if stopping.Load() {
			return
		}

		resolved := loadConfig(rootDir)
		handler, err := newPanelHandler(resolved)
		if err != nil {
			msg := fmt.Sprintf("初始化本地代理服务失败：%v", err)
			log.Printf("[launcher] %s", msg)
			showErrorDialog("Mihomo Stack 启动失败", msg)
			requestTrayQuit()
			return
		}

		localServer := &http.Server{
			Addr:    resolved.PanelAddr(),
			Handler: handler,
		}
		localSup := NewSupervisor(resolved)
		if err := localSup.StartAll(); err != nil {
			msg := fmt.Sprintf("启动子服务失败：%v\n请查看 logs 目录下的日志文件。", err)
			log.Printf("[launcher] %s", msg)
			showErrorDialog("Mihomo Stack 启动失败", msg)
			requestTrayQuit()
			return
		}

		mu.Lock()
		if stopping.Load() {
			mu.Unlock()
			localSup.StopAll()
			return
		}
		cfg = resolved
		server = localServer
		sup = localSup
		mu.Unlock()

		updateTrayTooltip(fmt.Sprintf("Mihomo Stack (%s)", resolved.PanelURL()), "", "")

		srvErrCh := make(chan error, 1)
		go func() {
			log.Printf("[launcher] panel reverse proxy listening on http://%s", resolved.PanelAddr())
			if err := localServer.ListenAndServe(); err != nil && err != http.ErrServerClosed {
				srvErrCh <- err
			}
		}()

		go func() {
			if err := <-srvErrCh; err != nil {
				msg := fmt.Sprintf("监听面板端口 %s 失败：%v", resolved.PanelAddr(), err)
				log.Printf("[launcher] %s", msg)
				localSup.StopAll()
				showErrorDialog("Mihomo Stack 启动失败", msg)
				requestTrayQuit()
			}
		}()

		readyAddr := fmt.Sprintf("127.0.0.1:%d", resolved.PanelPort)
		if waitForTCP(readyAddr, 10*time.Second) {
			_ = waitForTCP(fmt.Sprintf("127.0.0.1:%d", resolved.ControllerPort), 5*time.Second)
			_ = waitForTCP(fmt.Sprintf("127.0.0.1:%d", resolved.SyncAPIPort), 5*time.Second)
			if !*noBrowser && !stopping.Load() {
				openBrowser(resolved.PanelURL())
			}
		} else {
			log.Printf("[launcher] panel port %s did not become ready in time", readyAddr)
		}
	}

	initTip := "Mihomo Stack"
	if bundle != nil && bundleNeedsExtract(bundle, rootDir) {
		initTip = "Mihomo Stack（正在初始化...）"
	} else {
		initTip = fmt.Sprintf("Mihomo Stack (%s)", cfg.PanelURL())
	}

	runTrayLoop(
		initTip,
		onReady,
		func() { openBrowser(getCfg().PanelURL()) },
		func() { openFolder(getCfg().ConfigDir) },
		func() { openFolder(getCfg().LogsDir) },
		func() {
			mu.RLock()
			sp := sup
			mu.RUnlock()
			if sp == nil {
				return
			}
			log.Printf("[launcher] restarting services...")
			if err := sp.RestartAll(); err != nil {
				log.Printf("[launcher] restart failed: %v", err)
				showErrorDialog("Mihomo Stack 重启失败", err.Error())
			}
		},
		shutdown,
	)
}
