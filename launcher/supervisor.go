package main

import (
	"fmt"
	"log"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"time"
)

type managedProc struct {
	name string
	cmd  *exec.Cmd
	log  *os.File
}

type Supervisor struct {
	cfg   *Config
	mu    sync.Mutex
	procs []*managedProc
	job   uintptr
}

func NewSupervisor(cfg *Config) *Supervisor {
	return &Supervisor{cfg: cfg}
}

func (s *Supervisor) StartAll() error {
	s.mu.Lock()
	defer s.mu.Unlock()

	if err := s.cfg.ensureDirectoriesAndConfig(); err != nil {
		return err
	}

	if s.job == 0 {
		job, err := createProcessJob()
		if err != nil {
			log.Printf("[supervisor] warning: failed to create job object: %v", err)
		} else {
			s.job = job
		}
	}

	env := s.cfg.childBaseEnv()

	specs := []struct {
		name string
		bin  string
		args []string
		dir  string
		env  []string
	}{
		{
			name: "mihomo",
			bin:  s.cfg.MihomoBin,
			args: []string{"-d", s.cfg.ConfigDir, "-f", s.cfg.GeneratedConfigPath()},
			dir:  s.cfg.ConfigDir,
			env:  env,
		},
		{
			name: "sub-store",
			bin:  s.cfg.NodeBin,
			args: []string{filepath.Join(s.cfg.SubStoreDir, "sub-store.bundle.js")},
			dir:  s.cfg.SubStoreDataDir,
			env: append(append([]string(nil), env...),
				"SUB_STORE_DOCKER=true",
				"SUB_STORE_FRONTEND_PATH="+filepath.Join(s.cfg.SubStoreDir, "frontend"),
				"SUB_STORE_DATA_BASE_PATH="+s.cfg.SubStoreDataDir,
				fmt.Sprintf("SUB_STORE_FRONTEND_PORT=%d", s.cfg.SubStorePort),
				fmt.Sprintf("SUB_STORE_FRONTEND_HOST=%s", "127.0.0.1"),
				fmt.Sprintf("SUB_STORE_BACKEND_API_PORT=%d", s.cfg.SubStoreBackPort),
				fmt.Sprintf("SUB_STORE_BACKEND_API_HOST=%s", "127.0.0.1"),
				"SUB_STORE_FRONTEND_BACKEND_PATH=/",
			),
		},
		{
			name: "mihomo-sync",
			bin:  s.cfg.PythonBin,
			args: []string{"-u", filepath.Join(s.cfg.ScriptsDir, "auto_sync.py"), "--loop"},
			dir:  s.cfg.RootDir,
			env:  env,
		},
	}

	for _, spec := range specs {
		if _, err := os.Stat(spec.bin); err != nil {
			s.stopAllLocked()
			return fmt.Errorf("missing %s binary: %s", spec.name, spec.bin)
		}
		logPath := filepath.Join(s.cfg.LogsDir, spec.name+".log")
		lf, err := os.OpenFile(logPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
		if err != nil {
			s.stopAllLocked()
			return fmt.Errorf("open log %s: %w", logPath, err)
		}
		cmd := exec.Command(spec.bin, spec.args...)
		cmd.Dir = spec.dir
		cmd.Env = spec.env
		cmd.Stdout = lf
		cmd.Stderr = lf
		configureSysProcAttr(cmd)

		if err := cmd.Start(); err != nil {
			_ = lf.Close()
			s.stopAllLocked()
			return fmt.Errorf("start %s: %w", spec.name, err)
		}
		if s.job != 0 {
			if err := assignProcessToJob(s.job, cmd); err != nil {
				log.Printf("[supervisor] warning: failed to assign %s to job object: %v", spec.name, err)
			}
		}
		log.Printf("[supervisor] started %s (pid=%d)", spec.name, cmd.Process.Pid)
		p := &managedProc{name: spec.name, cmd: cmd, log: lf}
		s.procs = append(s.procs, p)

		go func(mp *managedProc) {
			err := mp.cmd.Wait()
			log.Printf("[supervisor] %s exited (pid=%d, err=%v)", mp.name, mp.cmd.Process.Pid, err)
		}(p)
	}

	return nil
}

func (s *Supervisor) StopAll() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.stopAllLocked()
}

func (s *Supervisor) stopAllLocked() {
	for i := len(s.procs) - 1; i >= 0; i-- {
		p := s.procs[i]
		if p.cmd != nil && p.cmd.Process != nil {
			_ = terminateProcess(p.cmd.Process)
		}
		if p.log != nil {
			_ = p.log.Close()
		}
	}
	s.procs = nil
	if s.job != 0 {
		closeProcessJob(s.job)
		s.job = 0
	}
}

func (s *Supervisor) RestartAll() error {
	s.StopAll()
	time.Sleep(400 * time.Millisecond)
	return s.StartAll()
}

func waitForTCP(addr string, timeout time.Duration) bool {
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		conn, err := net.DialTimeout("tcp", addr, 300*time.Millisecond)
		if err == nil {
			_ = conn.Close()
			return true
		}
		time.Sleep(250 * time.Millisecond)
	}
	return false
}
