//go:build windows

// Native x64, no installed language runtime. One private, verified image per version.
package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

//go:embed payload.zip
var payload []byte

// Set by the build, independently of the cached runtime and its manifest.
var indexHash string
var version string
var ui = syscall.NewLazyDLL("user32.dll")

func message(s string) {
	body, _ := syscall.UTF16PtrFromString(s)
	title, _ := syscall.UTF16PtrFromString("DBTurbo · 数据库快传助手")
	ui.NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(body)), uintptr(unsafe.Pointer(title)), 0x10)
}
func splash(text string) (func(int), func()) {
	// Basic, resource-free progress display before the widget runtime is available.
	w, _, _ := ui.NewProc("GetSystemMetrics").Call(0)
	h, _, _ := ui.NewProc("GetSystemMetrics").Call(1)
	class, _ := syscall.UTF16PtrFromString("STATIC")
	caption, _ := syscall.UTF16PtrFromString(text)
	box, _, _ := ui.NewProc("CreateWindowExW").Call(0x00000081, uintptr(unsafe.Pointer(class)), uintptr(unsafe.Pointer(caption)), 0x90000201, (w-420)/2, (h-80)/2, 420, 80, 0, 0, 0, 0)
	if box == 0 {
		return func(int) {}, func() {}
	}
	font, _, _ := syscall.NewLazyDLL("gdi32.dll").NewProc("GetStockObject").Call(17)
	ui.NewProc("SendMessageW").Call(box, 0x30, font, 1)
	ui.NewProc("UpdateWindow").Call(box)
	peek := ui.NewProc("PeekMessageW")
	dispatch := ui.NewProc("DispatchMessageW")
	update := ui.NewProc("UpdateWindow")
	setText := ui.NewProc("SetWindowTextW")
	var last = -1
	progress := func(percent int) {
		// Pump only this splash window while the first-run runtime is expanded.
		var msg [8]uintptr
		for i := 0; i < 12; i++ {
			ok, _, _ := peek.Call(uintptr(unsafe.Pointer(&msg[0])), box, 0, 0, 1)
			if ok == 0 {
				break
			}
			dispatch.Call(uintptr(unsafe.Pointer(&msg[0])))
		}
		if percent != last {
			caption, _ := syscall.UTF16PtrFromString(fmt.Sprintf("%s    %d%%", text, percent))
			setText.Call(box, uintptr(unsafe.Pointer(caption)))
			update.Call(box)
			last = percent
		}
	}
	return progress, func() { ui.NewProc("DestroyWindow").Call(box) }
}

type record struct {
	Hash string
	Size int64
}
type manifest map[string]record

func available(path string) bool {
	p, e := syscall.UTF16PtrFromString(path)
	if e != nil {
		return false
	}
	flags, err := syscall.GetFileAttributes(p)
	return err == nil && flags&syscall.FILE_ATTRIBUTE_REPARSE_POINT == 0
}
func digest(x []byte) string { h := sha256.Sum256(x); return hex.EncodeToString(h[:]) }

func inventory(archive *zip.Reader) (manifest, error) {
	for _, f := range archive.File {
		if f.Name != "file-index.json" {
			continue
		}
		if f.UncompressedSize64 > 4*1024*1024 {
			return nil, errors.New("index too large")
		}
		z, e := f.Open()
		if e != nil {
			return nil, e
		}
		raw, e := io.ReadAll(z)
		z.Close()
		if e != nil || digest(raw) != indexHash {
			return nil, errors.New("bad index")
		}
		var result manifest
		if json.Unmarshal(raw, &result) != nil || len(result) < 100 || len(result) != len(archive.File)-1 {
			return nil, errors.New("invalid content")
		}
		return result, nil
	}
	return nil, errors.New("no file list")
}

func extract(archive *zip.Reader, root string, index manifest, progress func(int)) error {
	var total, done int64
	for _, record := range index {
		total += record.Size
	}
	if total <= 0 {
		return errors.New("invalid content")
	}
	for _, f := range archive.File {
		if f.Name == "file-index.json" {
			continue
		}
		item, ok := index[f.Name]
		name := filepath.FromSlash(f.Name)
		if !ok || !filepath.IsLocal(name) || filepath.Clean(name) != name || strings.Contains(name, ":") || f.Mode()&os.ModeSymlink != 0 || int64(f.UncompressedSize64) != item.Size {
			return errors.New("invalid entry")
		}
		dest := filepath.Join(root, name)
		if e := os.MkdirAll(filepath.Dir(dest), 0700); e != nil {
			return e
		}
		z, e := f.Open()
		if e != nil {
			return e
		}
		file, e := os.OpenFile(dest, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if e != nil {
			z.Close()
			return e
		}
		h := sha256.New()
		n, err := io.Copy(io.MultiWriter(file, h), z)
		z.Close()
		e = file.Close()
		if err != nil || e != nil || n != item.Size || hex.EncodeToString(h.Sum(nil)) != item.Hash {
			return errors.New("extraction error")
		}
		done += n
		progress(int(100 * done / total))
	}
	return nil
}

func verify(root string, index manifest) bool {
	n := 0
	err := filepath.WalkDir(root, func(p string, d os.DirEntry, e error) error {
		if e != nil || !available(p) {
			return errors.New("invalid local path")
		}
		if d.IsDir() {
			return nil
		}
		rel, e := filepath.Rel(root, p)
		if e != nil {
			return e
		}
		entry, ok := index[filepath.ToSlash(rel)]
		if !ok {
			return errors.New("unexpected file")
		}
		f, e := os.Open(p)
		if e != nil {
			return e
		}
		h := sha256.New()
		sz, e := io.Copy(h, f)
		f.Close()
		if e != nil || sz != entry.Size || hex.EncodeToString(h.Sum(nil)) != entry.Hash {
			return errors.New("content changed")
		}
		n++
		return nil
	})
	return err == nil && n == len(index)
}

func prepare(show bool) (string, error) {
	archive, e := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if e != nil {
		return "", e
	}
	index, e := inventory(archive)
	if e != nil {
		return "", e
	}
	l, e := os.UserCacheDir()
	if e != nil || !filepath.IsAbs(l) {
		return "", errors.New("invalid user profile")
	}
	home := filepath.Join(l, "SqlRestoreKit")
	container := filepath.Join(home, "versions")
	for _, p := range []string{home, container} {
		if e = os.MkdirAll(p, 0700); e != nil || !available(p) {
			return "", errors.New("profile path unavailable")
		}
	}
	dest := filepath.Join(container, version+"-"+indexHash[:14])
	if _, e = os.Lstat(dest); e == nil {
		if verify(dest, index) {
			return dest, nil
		}
		return "", errors.New("invalid cache")
	}
	progress := func(int) {}
	if show {
		var closeSplash func()
		progress, closeSplash = splash("DBTurbo · 数据库快传助手  ·  正在准备首次运行所需的组件")
		defer closeSplash()
	}
	tmp, e := os.MkdirTemp(container, "initializing-")
	if e != nil {
		return "", e
	}
	created, statErr := os.Lstat(tmp)
	if statErr != nil {
		return "", statErr
	}
	defer func() {
		// Never follow reparse points or clean any other version, profile or user files.
		actual, resolveErr := filepath.EvalSymlinks(tmp)
		current, err := os.Lstat(tmp)
		if err == nil && resolveErr == nil && os.SameFile(created, current) && available(tmp) &&
			filepath.IsAbs(actual) && strings.EqualFold(actual, tmp) && strings.EqualFold(filepath.Dir(actual), container) &&
			strings.HasPrefix(filepath.Base(actual), "initializing-") {
			os.RemoveAll(tmp)
		}
	}()
	if e = extract(archive, tmp, index, progress); e != nil {
		return "", e
	}
	// Scanners can briefly hold a DLL in the completed directory. Keep the
	// directory private until an atomic rename succeeds, never merge installs.
	for attempt := 0; attempt < 9; attempt++ {
		e = os.Rename(tmp, dest)
		if e == nil || verify(dest, index) {
			return dest, nil
		}
		if !(errors.Is(e, syscall.ERROR_ACCESS_DENIED) || errors.Is(e, syscall.Errno(32))) {
			break
		}
		time.Sleep(time.Duration(80*(attempt+1)) * time.Millisecond)
	}
	return "", e
}

func failedCheck(err error) {
	// Do not include absolute paths or environment values in the report.
	reason := "bootstrap"
	var no syscall.Errno
	if errors.As(err, &no) {
		reason = fmt.Sprintf("win32-%d", uint32(no))
	} else {
		switch err.Error() {
		case "no file list", "invalid content", "bad index", "invalid user profile", "profile path unavailable",
			"invalid cache", "invalid entry", "extraction error", "index too large":
			reason = err.Error()
		}
	}
	if root, e := os.UserCacheDir(); e == nil && filepath.IsAbs(root) {
		parent := filepath.Join(root, "SqlRestoreKit")
		dir := filepath.Join(parent, "diagnostics")
		if available(parent) && os.MkdirAll(dir, 0700) == nil && available(dir) {
			if f, e := os.CreateTemp(dir, "selftest-*.json"); e == nil {
				json.NewEncoder(f).Encode(map[string]string{"stage": "launcher", "status": "failed", "error": reason, "version": version})
				f.Close()
			}
		}
	}
}

func main() {
	runtime.LockOSThread()
	args := os.Args[1:]
	probe := len(args) == 2 && args[0] == "--update-check" && args[1] == version
	test := (len(args) == 1 && args[0] == "--self-test") || probe
	if len(args) > 0 && !test {
		os.Exit(64)
	}
	root, e := prepare(!test)
	if e != nil {
		if test {
			failedCheck(e)
		}
		if !test {
			instruction := "无法准备离线组件。请检查用户目录权限、磁盘余量和安装包完整性。"
			if e.Error() == "invalid cache" {
				instruction = "本机运行组件校验失败。请保留任务记录，在应用关闭后将用户目录中 SqlRestoreKit 的 versions 子目录重命名，再重新打开原版程序。"
			}
			message(instruction)
		}
		os.Exit(65)
	}
	python := filepath.Join(root, "python", "pythonw.exe")
	if test {
		python = filepath.Join(root, "python", "python.exe")
	}
	cmd := exec.Command(python, append([]string{"-I", "-S", "-B", "-X", "utf8", filepath.Join(root, "scripts", "desktop.py")}, args...)...)
	cmd.Dir = root
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000}
	cmd.Env = []string{}
	for _, v := range os.Environ() {
		name, _, _ := strings.Cut(v, "=")
		skip := false
		for _, p := range []string{"JAVA_", "_JAVA_", "JDK_JAVA", "CLASSPATH", "PYTHON", "QT_", "QML", "SQLRK_", "OB_RESTORE_"} {
			if strings.HasPrefix(strings.ToUpper(name), p) {
				skip = true
				break
			}
		}
		if !skip {
			cmd.Env = append(cmd.Env, v)
		}
	}
	if e = cmd.Run(); e != nil {
		if test {
			fmt.Fprintln(os.Stderr, "self-test failed")
			os.Exit(1)
		}
		if _, ok := e.(*exec.ExitError); !ok {
			message("无法启动客户端，请核对应用执行权限。")
		}
		os.Exit(1)
	}
}
