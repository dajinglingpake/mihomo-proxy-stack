//go:build !windows

package main

import (
	"os"
	"os/signal"
	"syscall"
)

func runTrayLoop(title string, onOpenPanel, onOpenCfg, onOpenLogs, onRestart, onExit func()) {
	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	<-sigCh
	if onExit != nil {
		onExit()
	}
}
