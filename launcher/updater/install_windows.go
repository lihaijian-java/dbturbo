package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

var kernel = syscall.NewLazyDLL("kernel32.dll")

type pending struct {
	launcher                   syscall.Handle
	source, stage, dir, backup string
	original                   os.FileInfo
	item                       asset
}

// Resolve the actual running launcher, never an install destination supplied
// on the command line or in a downloaded document.
func parentOf(pid uint32) (uint32, error) {
	snapshot, err := syscall.CreateToolhelp32Snapshot(syscall.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return 0, notInstalled
	}
	defer syscall.CloseHandle(snapshot)
	var item syscall.ProcessEntry32
	item.Size = uint32(unsafe.Sizeof(item))
	for err = syscall.Process32First(snapshot, &item); err == nil; err = syscall.Process32Next(snapshot, &item) {
		if item.ProcessID == pid {
			return item.ParentProcessID, nil
		}
	}
	return 0, notInstalled
}

func process(pid uint32) (syscall.Handle, string, error) {
	if pid == 0 {
		return 0, "", notInstalled
	}
	handle, err := syscall.OpenProcess(0x1000|syscall.SYNCHRONIZE, false, pid)
	if err != nil {
		return 0, "", notInstalled
	}
	path := make([]uint16, 32768)
	n := uint32(len(path))
	ret, _, _ := kernel.NewProc("QueryFullProcessImageNameW").Call(uintptr(handle), 0,
		uintptr(unsafe.Pointer(&path[0])), uintptr(unsafe.Pointer(&n)))
	if ret == 0 {
		syscall.CloseHandle(handle)
		return 0, "", notInstalled
	}
	return handle, syscall.UTF16ToString(path[:n]), nil
}

func currentLauncher() (syscall.Handle, string, error) {
	self, err := os.Executable()
	if err != nil || !ordinary(self, false) {
		return 0, "", notInstalled
	}
	runtimeDir := filepath.Dir(filepath.Dir(self))
	pid := uint32(os.Getppid())
	gui, python, err := process(pid)
	if err != nil {
		return 0, "", err
	}
	defer syscall.CloseHandle(gui)
	if !samePath(python, filepath.Join(runtimeDir, "python", "pythonw.exe")) {
		return 0, "", notInstalled
	}
	stub, err := parentOf(pid)
	if err != nil {
		return 0, "", err
	}
	handle, path, err := process(stub)
	if err != nil {
		return 0, "", err
	}
	name := strings.ToLower(filepath.Base(path))
	if !strings.HasPrefix(name, "dbturbo") || !strings.HasSuffix(name, ".exe") ||
		strings.HasPrefix(path, "\\\\") || !ordinary(path, false) {
		syscall.CloseHandle(handle)
		return 0, "", notInstalled
	}
	return handle, path, nil
}

func (p *pending) cleanup() {
	if p.dir != "" && ordinary(p.dir, true) {
		os.Remove(p.stage)
		os.Remove(p.dir)
	}
	if p.launcher != 0 {
		syscall.CloseHandle(p.launcher)
	}
}

func prepare(ctx context.Context, src string, item asset, target string) (*pending, error) {
	handle, path, err := currentLauncher()
	if err != nil {
		return nil, err
	}
	p := &pending{launcher: handle, source: path, item: item}
	ok := false
	defer func() {
		if !ok {
			p.cleanup()
		}
	}()
	p.original, err = currentImage(path)
	if err != nil {
		return nil, notInstalled
	}
	p.dir, err = os.MkdirTemp(filepath.Dir(path), ".dbturbo-")
	if err != nil || !ordinary(p.dir, true) {
		return nil, notInstalled
	}
	p.backup = path + ".before-" + version + "-" + strings.TrimPrefix(filepath.Base(p.dir), ".dbturbo-") + ".exe"
	p.stage = filepath.Join(p.dir, "DBTurbo.exe")
	file, err := regularInput(src, item.Size)
	if err != nil {
		return nil, err
	}
	defer file.Close()
	if err = writeNew(ctx, p.stage, file, item, nil); err != nil {
		return nil, err
	}
	if phase("testing") != nil {
		return nil, access
	}
	timeout, cancel := context.WithTimeout(ctx, 180*time.Second)
	defer cancel()
	cmd := exec.CommandContext(timeout, p.stage, "--update-check", target)
	cmd.Dir = p.dir
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000}
	if cmd.Run() != nil {
		return nil, failedProbe
	}
	ok = true
	return p, nil
}

func replaceFile(dst, src, backup string) error {
	name, err := syscall.UTF16PtrFromString(dst)
	if err != nil {
		return access
	}
	next, err := syscall.UTF16PtrFromString(src)
	if err != nil {
		return access
	}
	previous, err := syscall.UTF16PtrFromString(backup)
	if err != nil {
		return access
	}
	ret, _, failure := kernel.NewProc("ReplaceFileW").Call(uintptr(unsafe.Pointer(name)),
		uintptr(unsafe.Pointer(next)), uintptr(unsafe.Pointer(previous)), 0, 0, 0)
	if ret == 0 {
		return failure
	}
	return nil
}

// Pin the file identity using an open handle. On Windows an os.Lstat
// result may defer reading the file ID until a later os.SameFile call.
func currentImage(path string) (os.FileInfo, error) {
	if !ordinary(path, false) {
		return nil, notInstalled
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, notInstalled
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return nil, notInstalled
	}
	return info, nil
}

func sameImage(path string, original os.FileInfo) bool {
	info, err := currentImage(path)
	return err == nil && os.SameFile(original, info) && info.Size() == original.Size() &&
		info.ModTime().Equal(original.ModTime())
}

func transientReplace(err error) bool {
	switch err {
	case syscall.ERROR_ACCESS_DENIED, syscall.Errno(32), syscall.Errno(33),
		syscall.Errno(110), syscall.Errno(1175), syscall.Errno(1176), syscall.Errno(1224):
		return true
	}
	return false
}

// An executable can remain mapped for a short time after the launcher
// exits. Retry only while both inputs still match and no backup exists.
func (p *pending) promote() error {
	for _, delay := range [...]time.Duration{0, 80, 160, 320, 640, 1000, 1500} {
		time.Sleep(delay * time.Millisecond)
		if !sameImage(p.source, p.original) {
			return notInstalled
		}
		if _, err := os.Lstat(p.backup); !os.IsNotExist(err) {
			return access
		}
		if err := checkFile(p.stage, p.item); err != nil {
			return err
		}
		err := replaceFile(p.source, p.stage, p.backup)
		if err == nil {
			return nil
		}
		if _, stat := os.Lstat(p.source); os.IsNotExist(stat) && sameImage(p.backup, p.original) {
			// ERROR_UNABLE_TO_MOVE_REPLACEMENT_2 may leave the old
			// program at the backup path. Never overwrite a new file.
			from, e1 := syscall.UTF16PtrFromString(p.backup)
			to, e2 := syscall.UTF16PtrFromString(p.source)
			if e1 == nil && e2 == nil {
				syscall.MoveFile(from, to)
			}
			return access
		}
		if !transientReplace(err) {
			return access
		}
	}
	return access
}

func (p *pending) replace() error {
	result, err := syscall.WaitForSingleObject(p.launcher, 45000)
	if err != nil || result != syscall.WAIT_OBJECT_0 {
		return notInstalled
	}
	syscall.CloseHandle(p.launcher)
	p.launcher = 0
	if err = p.promote(); err != nil {
		return err
	}
	if checkFile(p.source, p.item) != nil || exec.Command(p.source).Start() != nil {
		replaceFile(p.source, p.backup, p.stage)
		return failedProbe
	}
	return nil
}

func notifyFailure() {
	body, _ := syscall.UTF16PtrFromString("更新未完成。请检查安装目录和旧版备份。用户连接与任务未被替换。")
	title, _ := syscall.UTF16PtrFromString("DBTurbo")
	syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(0,
		uintptr(unsafe.Pointer(body)), uintptr(unsafe.Pointer(title)), 0x10)
}
