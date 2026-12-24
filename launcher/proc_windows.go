//go:build windows

package main

import (
	"fmt"
	"os"
	"os/exec"
	"syscall"
	"unsafe"
)

const (
	createNoWindow              = 0x08000000
	jobObjectExtendedLimitInfo  = 9
	jobObjectLimitKillOnClose   = 0x00002000
	processSetQuota             = 0x0100
	processTerminate            = 0x0001
	errorAlreadyExists          = 183
	mbIconError                 = 0x00000010
	mbOK                        = 0x00000000
)

var (
	kernel32                 = syscall.NewLazyDLL("kernel32.dll")
	procCreateJobObjectW     = kernel32.NewProc("CreateJobObjectW")
	procSetInfoJobObject     = kernel32.NewProc("SetInformationJobObject")
	procAssignProcessToJob   = kernel32.NewProc("AssignProcessToJobObject")
	procCreateMutexW         = kernel32.NewProc("CreateMutexW")
	user32                   = syscall.NewLazyDLL("user32.dll")
	procMessageBoxW          = user32.NewProc("MessageBoxW")
)

type jobObjectBasicLimitInformation struct {
	PerProcessUserTimeLimit int64
	PerJobUserTimeLimit     int64
	LimitFlags              uint32
	MinimumWorkingSetSize   uintptr
	MaximumWorkingSetSize   uintptr
	ActiveProcessLimit      uint32
	Affinity                uintptr
	PriorityClass           uint32
	SchedulingClass         uint32
}

type ioCounters struct {
	ReadOperationCount  uint64
	WriteOperationCount uint64
	OtherOperationCount uint64
	ReadTransferCount   uint64
	WriteTransferCount  uint64
	OtherTransferCount  uint64
}

type jobObjectExtendedLimitInformation struct {
	BasicLimitInformation jobObjectBasicLimitInformation
	IoInfo                ioCounters
	ProcessMemoryLimit    uintptr
	JobMemoryLimit        uintptr
	PeakProcessMemoryUsed uintptr
	PeakJobMemoryUsed     uintptr
}

func configureSysProcAttr(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: createNoWindow,
	}
}

func createProcessJob() (uintptr, error) {
	job, _, err := procCreateJobObjectW.Call(0, 0)
	if job == 0 {
		return 0, fmt.Errorf("CreateJobObjectW: %w", err)
	}
	var info jobObjectExtendedLimitInformation
	info.BasicLimitInformation.LimitFlags = jobObjectLimitKillOnClose
	ret, _, err := procSetInfoJobObject.Call(
		job,
		jobObjectExtendedLimitInfo,
		uintptr(unsafe.Pointer(&info)),
		unsafe.Sizeof(info),
	)
	if ret == 0 {
		_ = syscall.CloseHandle(syscall.Handle(job))
		return 0, fmt.Errorf("SetInformationJobObject: %w", err)
	}
	return job, nil
}

func assignProcessToJob(job uintptr, cmd *exec.Cmd) error {
	h, err := syscall.OpenProcess(processSetQuota|processTerminate, false, uint32(cmd.Process.Pid))
	if err != nil {
		return fmt.Errorf("OpenProcess(%d): %w", cmd.Process.Pid, err)
	}
	defer syscall.CloseHandle(h)

	ret, _, callErr := procAssignProcessToJob.Call(job, uintptr(h))
	if ret == 0 {
		return fmt.Errorf("AssignProcessToJobObject: %w", callErr)
	}
	return nil
}

func closeProcessJob(job uintptr) {
	if job != 0 {
		_ = syscall.CloseHandle(syscall.Handle(job))
	}
}

func terminateProcess(p *os.Process) error {
	return p.Kill()
}

func acquireSingleInstance() (uintptr, bool) {
	name, _ := syscall.UTF16PtrFromString(`Local\MihomoStackPortableLauncher`)
	h, _, err := procCreateMutexW.Call(0, 0, uintptr(unsafe.Pointer(name)))
	if h == 0 {
		return 0, true
	}
	if err == syscall.Errno(errorAlreadyExists) {
		_ = syscall.CloseHandle(syscall.Handle(h))
		return 0, false
	}
	return h, true
}

func releaseSingleInstance(h uintptr) {
	if h != 0 {
		_ = syscall.CloseHandle(syscall.Handle(h))
	}
}

func openBrowser(rawURL string) {
	cmd := exec.Command("rundll32", "url.dll,FileProtocolHandler", rawURL)
	configureSysProcAttr(cmd)
	_ = cmd.Start()
}

func openFolder(path string) {
	cmd := exec.Command("explorer.exe", path)
	_ = cmd.Start()
}

func showErrorDialog(title, msg string) {
	t, _ := syscall.UTF16PtrFromString(title)
	m, _ := syscall.UTF16PtrFromString(msg)
	_, _, _ = procMessageBoxW.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), mbOK|mbIconError)
}
