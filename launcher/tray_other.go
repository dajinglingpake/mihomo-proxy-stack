//go:build !windows

package main

import (
	"log"
	"os"
	"os/signal"
	"syscall"
)

func updateTrayTooltip(tip string, balloonTitle string, balloonMsg string) {
	if balloonMsg != "" {
		log.Printf("[tray] %s: %s (%s)", balloonTitle, balloonMsg, tip)
	}
}

func requestTrayQuit() {
	p, err := os.FindProcess(os.Getpid())
	if err == nil {
		_ = p.Signal(syscall.SIGTERM)
	}
}

func runTrayLoop(title string, onReady, onOpenPanel, onOpenCfg, onOpenLogs, onRestart, onExit func()) {
	if onReady != nil {
		go onReady()
	}
	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	<-sigCh
	if onExit != nil {
		onExit()
	}
}
