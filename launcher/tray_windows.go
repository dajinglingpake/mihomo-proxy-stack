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
	nimAdd        = 0x00000000
	nimDelete     = 0x00000002
	nifMessage    = 0x00000001
	nifIcon       = 0x00000002
	nifTip        = 0x00000004
	mfString      = 0x00000000
	mfSeparator   = 0x00000800
	tpmBottomAlign = 0x0020
	tpmRightButton = 0x0002
	idiApplication = 32512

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
	procGetModuleHandleW   = kernel32.NewProc("GetModuleHandleW")
	procDestroyWindow      = user32.NewProc("DestroyWindow")
	procCreateIconIndirect = user32.NewProc("CreateIconIndirect")
	procDestroyIcon        = user32.NewProc("DestroyIcon")
	gdi32                  = syscall.NewLazyDLL("gdi32.dll")
	procCreateBitmap       = gdi32.NewProc("CreateBitmap")
	procDeleteObject       = gdi32.NewProc("DeleteObject")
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

type iconInfo struct {
	FIcon    int32
	XHotspot uint32
	YHotspot uint32
	HbmMask  uintptr
	HbmColor uintptr
}

var trayCallbacks struct {
	hwnd        uintptr
	onOpenPanel func()
	onOpenCfg   func()
	onOpenLogs  func()
	onRestart   func()
	onExit      func()
}

func buildTrayIcon() (uintptr, bool) {
	const size = 32
	pixels := make([]uint32, size*size)
	// Draw a crisp teal rounded square with a simple white diamond/globe mark.
	for y := 0; y < size; y++ {
		for x := 0; x < size; x++ {
			dx := float64(x) - 15.5
			dy := float64(y) - 15.5
			ax := dx
			if ax < 0 {
				ax = -ax
			}
			ay := dy
			if ay < 0 {
				ay = -ay
			}
			// Rounded square SDF
			inSquare := ax <= 13.5 && ay <= 13.5 && !((ax > 9.5 && ay > 9.5) && (ax-9.5)*(ax-9.5)+(ay-9.5)*(ay-9.5) > 16.0)
			if !inSquare {
				pixels[y*size+x] = 0x00000000
				continue
			}
			color := uint32(0xFF1F7A57) // ARGB teal
			dist := ax + ay
			if (dist >= 6.5 && dist <= 9.0) || (ax <= 1.2 && ay <= 8.0) || (ay <= 1.2 && ax <= 8.0) {
				color = 0xFFFFFFFF
			}
			pixels[y*size+x] = color
		}
	}
	mask := make([]byte, (size/8)*size)
	hColor, _, _ := procCreateBitmap.Call(size, size, 1, 32, uintptr(unsafe.Pointer(&pixels[0])))
	hMask, _, _ := procCreateBitmap.Call(size, size, 1, 1, uintptr(unsafe.Pointer(&mask[0])))
	if hColor == 0 || hMask == 0 {
		if hColor != 0 {
			_, _, _ = procDeleteObject.Call(hColor)
		}
		if hMask != 0 {
			_, _, _ = procDeleteObject.Call(hMask)
		}
		icon, _, _ := procLoadIconW.Call(0, idiApplication)
		return icon, false
	}
	info := iconInfo{FIcon: 1, HbmMask: hMask, HbmColor: hColor}
	hIcon, _, _ := procCreateIconIndirect.Call(uintptr(unsafe.Pointer(&info)))
	_, _, _ = procDeleteObject.Call(hColor)
	_, _, _ = procDeleteObject.Call(hMask)
	if hIcon == 0 {
		icon, _, _ := procLoadIconW.Call(0, idiApplication)
		return icon, false
	}
	return hIcon, true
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

func runTrayLoop(title string, onOpenPanel, onOpenCfg, onOpenLogs, onRestart, onExit func()) {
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

	hIcon, customIcon := buildTrayIcon()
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
