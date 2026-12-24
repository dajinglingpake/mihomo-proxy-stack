//go:build !windows

package main

import (
	"log"
	"os"
	"os/exec"
	"syscall"
)

func configureSysProcAttr(cmd *exec.Cmd) {}

func createProcessJob() (uintptr, error) { return 0, nil }

func assignProcessToJob(job uintptr, cmd *exec.Cmd) error { return nil }

func closeProcessJob(job uintptr) {}

func terminateProcess(p *os.Process) error {
	if err := p.Signal(syscall.SIGTERM); err != nil {
		return p.Kill()
	}
	return nil
}

func acquireSingleInstance() (uintptr, bool) { return 0, true }

func releaseSingleInstance(h uintptr) {}

func openBrowser(rawURL string) {
	log.Printf("[launcher] open browser: %s", rawURL)
}

func openFolder(path string) {
	log.Printf("[launcher] open folder: %s", path)
}

func showErrorDialog(title, msg string) {
	log.Printf("[ERROR] %s: %s", title, msg)
}
