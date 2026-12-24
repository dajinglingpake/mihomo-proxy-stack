//go:build windows

package main

import (
	"log"
	"runtime"
	"syscall"
	"unsafe"
)

const (
	wmDestroy     = 0x0002
	wmCommand     = 0x0111
	wmUser        = 0x0400
	wmTrayIcon    = wmUser + 1
	wmLButtonUp   = 0x0202
	wmLButtonDbl  = 0x0203
	wmRButtonUp   = 0x0205
	nimAdd         = 0x00000000
	nimModify      = 0x00000001
	nimDelete      = 0x00000002
	nifMessage     = 0x00000001
	nifIcon        = 0x00000002
	nifTip         = 0x00000004
	nifInfo        = 0x00000010
	niifInfo       = 0x00000001
	mfString      = 0x00000000
	mfSeparator   = 0x00000800
	tpmBottomAlign = 0x0020
	tpmRightButton = 0x0002
	idiApplication = 32512
	imageIcon      = 1
	lrDefaultColor = 0x00000000
	smCxSmIcon     = 49
	smCySmIcon     = 50
	appIconResID   = 1

	menuOpenPanel   = 1001
	menuOpenConfig  = 1002
	menuOpenLogs    = 1003
	menuRestart     = 1004
	menuExit        = 1005
)

var (
	shell32                = syscall.NewLazyDLL("shell32.dll")
	procShellNotifyIconW   = shell32.NewProc("Shell_NotifyIconW")
	procRegisterClassExW   = user32.NewProc("RegisterClassExW")
	procCreateWindowExW    = user32.NewProc("CreateWindowExW")
	procDefWindowProcW     = user32.NewProc("DefWindowProcW")
	procGetMessageW        = user32.NewProc("GetMessageW")
	procTranslateMessage   = user32.NewProc("TranslateMessage")
	procDispatchMessageW   = user32.NewProc("DispatchMessageW")
	procPostQuitMessage    = user32.NewProc("PostQuitMessage")
	procCreatePopupMenu    = user32.NewProc("CreatePopupMenu")
	procAppendMenuW        = user32.NewProc("AppendMenuW")
	procTrackPopupMenu     = user32.NewProc("TrackPopupMenu")
	procDestroyMenu        = user32.NewProc("DestroyMenu")
	procGetCursorPos       = user32.NewProc("GetCursorPos")
	procSetForegroundWin   = user32.NewProc("SetForegroundWindow")
	procLoadIconW          = user32.NewProc("LoadIconW")
	procLoadImageW         = user32.NewProc("LoadImageW")
	procGetSystemMetrics   = user32.NewProc("GetSystemMetrics")
	procGetModuleHandleW   = kernel32.NewProc("GetModuleHandleW")
	procDestroyWindow      = user32.NewProc("DestroyWindow")
	procDestroyIcon        = user32.NewProc("DestroyIcon")
)

type point struct {
	X int32
	Y int32
}

type msg struct {
	HWnd    uintptr
	Message uint32
	WParam  uintptr
	LParam  uintptr
	Time    uint32
	Pt      point
}

type wndClassExW struct {
	CbSize        uint32
	Style         uint32
	LpfnWndProc   uintptr
	CbClsExtra    int32
	CbWndExtra    int32
	HInstance     uintptr
	HIcon         uintptr
	HCursor       uintptr
	HbrBackground uintptr
	LpszMenuName  *uint16
	LpszClassName *uint16
	HIconSm       uintptr
}

type notifyIconDataW struct {
	CbSize           uint32
	HWnd             uintptr
	UID              uint32
	UFlags           uint32
	UCallbackMessage uint32
	HIcon            uintptr
	SzTip            [128]uint16
	DwState          uint32
	DwStateMask      uint32
	SzInfo           [256]uint16
	UVersion         uint32
	SzInfoTitle      [64]uint16
	DwInfoFlags      uint32
	GuidItem         [16]byte
	HBalloonIcon     uintptr
}

var trayCallbacks struct {
	hwnd        uintptr
	onOpenPanel func()
	onOpenCfg   func()
	onOpenLogs  func()
	onRestart   func()
	onExit      func()
}

func loadEmbeddedTrayIcon(hInst uintptr) (uintptr, bool) {
	cx, _, _ := procGetSystemMetrics.Call(smCxSmIcon)
	cy, _, _ := procGetSystemMetrics.Call(smCySmIcon)
	if cx == 0 {
		cx = 16
	}
	if cy == 0 {
		cy = 16
	}
	hIcon, _, _ := procLoadImageW.Call(hInst, uintptr(appIconResID), imageIcon, cx, cy, lrDefaultColor)
	if hIcon != 0 {
		return hIcon, true
	}
	// Fallback to shared default icon resource
	fallback, _, _ := procLoadIconW.Call(hInst, uintptr(appIconResID))
	if fallback != 0 {
		return fallback, false
	}
	icon, _, _ := procLoadIconW.Call(0, idiApplication)
	return icon, false
}

func showTrayMenu(hwnd uintptr) {
	menu, _, _ := procCreatePopupMenu.Call()
	if menu == 0 {
		return
	}
	defer procDestroyMenu.Call(menu)

	addItem := func(id uintptr, label string) {
		p, _ := syscall.UTF16PtrFromString(label)
		_, _, _ = procAppendMenuW.Call(menu, mfString, id, uintptr(unsafe.Pointer(p)))
	}
	addItem(menuOpenPanel, "打开管理面板")
	addItem(menuOpenConfig, "打开配置目录")
	addItem(menuOpenLogs, "打开日志目录")
	addItem(menuRestart, "重启全部服务")
	_, _, _ = procAppendMenuW.Call(menu, mfSeparator, 0, 0)
	addItem(menuExit, "退出 Mihomo Stack")

	var pt point
	_, _, _ = procGetCursorPos.Call(uintptr(unsafe.Pointer(&pt)))
	_, _, _ = procSetForegroundWin.Call(hwnd)
	_, _, _ = procTrackPopupMenu.Call(menu, tpmBottomAlign|tpmRightButton, uintptr(pt.X), uintptr(pt.Y), 0, hwnd, 0)
}

func trayWndProc(hwnd uintptr, message uint32, wParam, lParam uintptr) uintptr {
	switch message {
	case wmTrayIcon:
		switch uint32(lParam & 0xFFFF) {
		case wmRButtonUp:
			showTrayMenu(hwnd)
			return 0
		case wmLButtonDbl, wmLButtonUp:
			if trayCallbacks.onOpenPanel != nil {
				go trayCallbacks.onOpenPanel()
			}
			return 0
		}
	case wmCommand:
		switch int(wParam & 0xFFFF) {
		case menuOpenPanel:
			if trayCallbacks.onOpenPanel != nil {
				go trayCallbacks.onOpenPanel()
			}
		case menuOpenConfig:
			if trayCallbacks.onOpenCfg != nil {
				go trayCallbacks.onOpenCfg()
			}
		case menuOpenLogs:
			if trayCallbacks.onOpenLogs != nil {
				go trayCallbacks.onOpenLogs()
			}
		case menuRestart:
			if trayCallbacks.onRestart != nil {
				go trayCallbacks.onRestart()
			}
		case menuExit:
			_, _, _ = procDestroyWindow.Call(hwnd)
		}
		return 0
	case wmDestroy:
		if trayCallbacks.onExit != nil {
			trayCallbacks.onExit()
		}
		_, _, _ = procPostQuitMessage.Call(0)
		return 0
	}
	ret, _, _ := procDefWindowProcW.Call(hwnd, uintptr(message), wParam, lParam)
	return ret
}

func updateTrayTooltip(tip string, balloonTitle string, balloonMsg string) {
	hwnd := trayCallbacks.hwnd
	if hwnd == 0 {
		return
	}
	var nid notifyIconDataW
	nid.CbSize = uint32(unsafe.Sizeof(nid))
	nid.HWnd = hwnd
	nid.UID = 1
	nid.UFlags = nifTip
	t, _ := syscall.UTF16FromString(tip)
	copy(nid.SzTip[:], t)
	if balloonMsg != "" {
		nid.UFlags |= nifInfo
		nid.DwInfoFlags = niifInfo
		bt, _ := syscall.UTF16FromString(balloonTitle)
		bm, _ := syscall.UTF16FromString(balloonMsg)
		copy(nid.SzInfoTitle[:], bt)
		copy(nid.SzInfo[:], bm)
	}
	_, _, _ = procShellNotifyIconW.Call(nimModify, uintptr(unsafe.Pointer(&nid)))
}

func requestTrayQuit() {
	if trayCallbacks.hwnd != 0 {
		_, _, _ = procDestroyWindow.Call(trayCallbacks.hwnd)
	}
}

func runTrayLoop(title string, onReady, onOpenPanel, onOpenCfg, onOpenLogs, onRestart, onExit func()) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()

	trayCallbacks.onOpenPanel = onOpenPanel
	trayCallbacks.onOpenCfg = onOpenCfg
	trayCallbacks.onOpenLogs = onOpenLogs
	trayCallbacks.onRestart = onRestart
	trayCallbacks.onExit = onExit

	hInst, _, _ := procGetModuleHandleW.Call(0)
	className, _ := syscall.UTF16PtrFromString("MihomoStackTrayWindow")
	wndProc := syscall.NewCallback(trayWndProc)

	wc := wndClassExW{
		CbSize:        uint32(unsafe.Sizeof(wndClassExW{})),
		LpfnWndProc:   wndProc,
		HInstance:     hInst,
		LpszClassName: className,
	}
	atom, _, err := procRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc)))
	if atom == 0 {
		log.Printf("[tray] RegisterClassExW failed: %v", err)
		return
	}

	windowName, _ := syscall.UTF16PtrFromString(title)
	hwnd, _, err := procCreateWindowExW.Call(
		0,
		uintptr(unsafe.Pointer(className)),
		uintptr(unsafe.Pointer(windowName)),
		0,
		0, 0, 0, 0,
		0, 0, hInst, 0,
	)
	if hwnd == 0 {
		log.Printf("[tray] CreateWindowExW failed: %v", err)
		return
	}
	trayCallbacks.hwnd = hwnd

	hIcon, customIcon := loadEmbeddedTrayIcon(hInst)
	var nid notifyIconDataW
	nid.CbSize = uint32(unsafe.Sizeof(nid))
	nid.HWnd = hwnd
	nid.UID = 1
	nid.UFlags = nifMessage | nifIcon | nifTip
	nid.UCallbackMessage = wmTrayIcon
	nid.HIcon = hIcon
	tip, _ := syscall.UTF16FromString(title)
	copy(nid.SzTip[:], tip)

	_, _, _ = procShellNotifyIconW.Call(nimAdd, uintptr(unsafe.Pointer(&nid)))
	defer func() {
		_, _, _ = procShellNotifyIconW.Call(nimDelete, uintptr(unsafe.Pointer(&nid)))
		if customIcon {
			_, _, _ = procDestroyIcon.Call(hIcon)
		}
	}()

	if onReady != nil {
		go onReady()
	}

	var m msg
	for {
		ret, _, _ := procGetMessageW.Call(uintptr(unsafe.Pointer(&m)), 0, 0, 0)
		if int32(ret) <= 0 {
			break
		}
		_, _, _ = procTranslateMessage.Call(uintptr(unsafe.Pointer(&m)))
		_, _, _ = procDispatchMessageW.Call(uintptr(unsafe.Pointer(&m)))
	}
}
