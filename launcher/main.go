package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

func defaultRootDir() string {
	exe, err := os.Executable()
	if err != nil {
		return "."
	}
	return filepath.Dir(exe)
}

func main() {
	rootFlag := flag.String("root", defaultRootDir(), "portable stack root directory")
	noBrowser := flag.Bool("no-browser", false, "do not automatically open browser on startup")
	checkOnly := flag.Bool("check-config", false, "print resolved config and exit")
	flag.Parse()

	cfg := loadConfig(*rootFlag)
	if *checkOnly {
		fmt.Printf("root=%s\npanel=%s\nlisten=%s\ncontroller=127.0.0.1:%d\nsubstore=127.0.0.1:%d\nsync=127.0.0.1:%d\nmixed=%d\nallow_lan=%v\nbind=%s\n",
			cfg.RootDir, cfg.PanelURL(), cfg.PanelAddr(),
			cfg.ControllerPort, cfg.SubStorePort, cfg.SyncAPIPort,
			cfg.MixedPort, cfg.AllowLAN, cfg.BindAddress)
		return
	}

	_ = os.MkdirAll(cfg.LogsDir, 0o755)
	launcherLogPath := filepath.Join(cfg.LogsDir, "launcher.log")
	if lf, err := os.OpenFile(launcherLogPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644); err == nil {
		log.SetOutput(lf)
		defer lf.Close()
	}

	mutex, ok := acquireSingleInstance()
	if !ok {
		if !*noBrowser {
			openBrowser(cfg.PanelURL())
		}
		return
	}
	defer releaseSingleInstance(mutex)

	log.Printf("[launcher] starting Mihomo Stack from %s (panel=%s)", cfg.RootDir, cfg.PanelURL())

	handler, err := newPanelHandler(cfg)
	if err != nil {
		msg := fmt.Sprintf("初始化本地代理服务失败：%v", err)
		log.Printf("[launcher] %s", msg)
		showErrorDialog("Mihomo Stack 启动失败", msg)
		os.Exit(1)
	}

	server := &http.Server{
		Addr:    cfg.PanelAddr(),
		Handler: handler,
	}

	sup := NewSupervisor(cfg)
	if err := sup.StartAll(); err != nil {
		msg := fmt.Sprintf("启动子服务失败：%v\n请查看 logs 目录下的日志文件。", err)
		log.Printf("[launcher] %s", msg)
		showErrorDialog("Mihomo Stack 启动失败", msg)
		os.Exit(1)
	}

	srvErrCh := make(chan error, 1)
	go func() {
		log.Printf("[launcher] panel reverse proxy listening on http://%s", cfg.PanelAddr())
		if err := server.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			srvErrCh <- err
		}
	}()

	go func() {
		readyAddr := fmt.Sprintf("127.0.0.1:%d", cfg.PanelPort)
		if waitForTCP(readyAddr, 10*time.Second) {
			// Give backend/sync a brief moment to bind before opening the dashboard.
			_ = waitForTCP(fmt.Sprintf("127.0.0.1:%d", cfg.ControllerPort), 5*time.Second)
			_ = waitForTCP(fmt.Sprintf("127.0.0.1:%d", cfg.SyncAPIPort), 5*time.Second)
			if !*noBrowser {
				openBrowser(cfg.PanelURL())
			}
		} else {
			log.Printf("[launcher] panel port %s did not become ready in time", readyAddr)
		}
	}()

	go func() {
		if err := <-srvErrCh; err != nil {
			msg := fmt.Sprintf("监听面板端口 %s 失败：%v", cfg.PanelAddr(), err)
			log.Printf("[launcher] %s", msg)
			sup.StopAll()
			showErrorDialog("Mihomo Stack 启动失败", msg)
			os.Exit(1)
		}
	}()

	shutdown := func() {
		log.Printf("[launcher] shutting down...")
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		_ = server.Shutdown(ctx)
		sup.StopAll()
		log.Printf("[launcher] shutdown complete")
	}

	tooltip := fmt.Sprintf("Mihomo Stack (%s)", cfg.PanelURL())
	runTrayLoop(
		tooltip,
		func() { openBrowser(cfg.PanelURL()) },
		func() { openFolder(cfg.ConfigDir) },
		func() { openFolder(cfg.LogsDir) },
		func() {
			log.Printf("[launcher] restarting services...")
			if err := sup.RestartAll(); err != nil {
				log.Printf("[launcher] restart failed: %v", err)
				showErrorDialog("Mihomo Stack 重启失败", err.Error())
			}
		},
		shutdown,
	)
}
