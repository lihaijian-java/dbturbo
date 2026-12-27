package main

import (
	"path/filepath"
	"syscall"
	"unsafe"
)

// The settings returned by WinHTTP belong to the current user.
func systemProxy() (string, string) {
	var config struct {
		AutoDetect                int32
		Config, Proxy, Exceptions *uint16
	}
	system := make([]uint16, 32768)
	n, _, _ := kernel.NewProc("GetSystemDirectoryW").Call(uintptr(unsafe.Pointer(&system[0])), uintptr(len(system)))
	if n == 0 || n >= uintptr(len(system)) {
		return "", ""
	}
	dll := filepath.Join(syscall.UTF16ToString(system[:n]), "winhttp.dll")
	proxy := syscall.NewLazyDLL(dll).NewProc("WinHttpGetIEProxyConfigForCurrentUser")
	if proxy.Find() != nil {
		return "", ""
	}
	status, _, _ := proxy.Call(uintptr(unsafe.Pointer(&config)))
	if status == 0 {
		return "", ""
	}
	for _, ptr := range []*uint16{config.Config, config.Proxy, config.Exceptions} {
		if ptr != nil {
			defer kernel.NewProc("GlobalFree").Call(uintptr(unsafe.Pointer(ptr)))
		}
	}
	read := func(ptr *uint16) string {
		if ptr == nil {
			return ""
		}
		n := 0
		for n < 32768 && *(*uint16)(unsafe.Add(unsafe.Pointer(ptr), 2*n)) != 0 {
			n++
		}
		if n == 32768 {
			return ""
		}
		return syscall.UTF16ToString(unsafe.Slice(ptr, n))
	}
	return read(config.Proxy), read(config.Exceptions)
}
