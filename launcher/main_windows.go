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
	"sync"
	"sync/atomic"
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
func splash(text string) (func(string), func()) {
	// Basic, resource-free progress display before the widget runtime is available.
	w, _, _ := ui.NewProc("GetSystemMetrics").Call(0)
	h, _, _ := ui.NewProc("GetSystemMetrics").Call(1)
	class, _ := syscall.UTF16PtrFromString("STATIC")
	caption, _ := syscall.UTF16PtrFromString(text)
	box, _, _ := ui.NewProc("CreateWindowExW").Call(0x00000081, uintptr(unsafe.Pointer(class)), uintptr(unsafe.Pointer(caption)), 0x90000201, (w-420)/2, (h-80)/2, 420, 80, 0, 0, 0, 0)
	if box == 0 {
		return func(string) {}, func() {}
	}
	font, _, _ := syscall.NewLazyDLL("gdi32.dll").NewProc("GetStockObject").Call(17)
	ui.NewProc("SendMessageW").Call(box, 0x30, font, 1)
	ui.NewProc("UpdateWindow").Call(box)
	peek := ui.NewProc("PeekMessageW")
	dispatch := ui.NewProc("DispatchMessageW")
	update := ui.NewProc("UpdateWindow")
	setText := ui.NewProc("SetWindowTextW")
	last := ""
	progress := func(text string) {
		// Pump only this splash window on the original OS thread.
		var msg [8]uintptr
		for i := 0; i < 12; i++ {
			ok, _, _ := peek.Call(uintptr(unsafe.Pointer(&msg[0])), box, 0, 0, 1)
			if ok == 0 {
				break
			}
			dispatch.Call(uintptr(unsafe.Pointer(&msg[0])))
		}
		if text != last {
			caption, _ := syscall.UTF16PtrFromString(text)
			setText.Call(box, uintptr(unsafe.Pointer(caption)))
			update.Call(box)
			last = text
		}
	}
	return progress, func() { ui.NewProc("DestroyWindow").Call(box) }
}

// Keep fast launches quiet. For a slower disk, use the same window from
// verification through Qt startup; never display a synthetic percentage.
type startup struct {
	enabled bool
	since   time.Time
	paint   func(string)
	destroy func()
	next    time.Time
}

func (s *startup) report(text string, percent int) {
	if !s.enabled || time.Since(s.since) < 450*time.Millisecond {
		return
	}
	now := time.Now()
	if percent >= 0 && percent < 100 && now.Before(s.next) {
		return
	}
	s.next = now.Add(60 * time.Millisecond)
	if percent >= 0 {
		text = fmt.Sprintf("%s  %d%%", text, percent)
	}
	text = "DBTurbo   ·   " + text
	if s.paint == nil {
		s.paint, s.destroy = splash(text)
	}
	s.paint(text)
}

func (s *startup) close() {
	if s.destroy != nil {
		s.destroy()
		s.destroy = nil
		s.paint = nil
	}
}

func (s *startup) waitForWindow(pid int) {
	if !s.enabled {
		return
	}
	h, err := syscall.OpenProcess(0x00100000|0x1000, false, uint32(pid))
	if err != nil {
		return
	}
	defer syscall.CloseHandle(h)
	wait := ui.NewProc("WaitForInputIdle")
	limit := time.Now().Add(8 * time.Second)
	for time.Now().Before(limit) {
		s.report("正在打开工作窗口…", -1)
		code, _, _ := wait.Call(uintptr(h), 80)
		if code != 258 {
			break
		} // WAIT_TIMEOUT
	}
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

// Each worker owns its I/O buffer. The caller owns progress and any Win32 UI.
// Wait for every handle to close on failure before touching the staging folder.
type imageFile struct {
	path    string
	meta    record
	zipFile *zip.File // nil when validating the installed image
}

func (job imageFile) process(buffer []byte) error {
	h := sha256.New()
	if job.zipFile == nil {
		f, err := os.Open(job.path)
		if err != nil {
			return err
		}
		n, copyErr := io.CopyBuffer(h, struct{ io.Reader }{f}, buffer)
		if closeErr := f.Close(); copyErr != nil || closeErr != nil || n != job.meta.Size || hex.EncodeToString(h.Sum(nil)) != job.meta.Hash {
			return errors.New("content changed")
		}
		return nil
	}
	z, err := job.zipFile.Open()
	if err != nil {
		return err
	}
	defer z.Close()
	f, err := os.OpenFile(job.path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	n, copyErr := io.CopyBuffer(io.MultiWriter(f, h), z, buffer)
	if closeErr := f.Close(); copyErr != nil || closeErr != nil || n != job.meta.Size || hex.EncodeToString(h.Sum(nil)) != job.meta.Hash {
		return errors.New("extraction error")
	}
	return nil
}

func processFiles(files []imageFile, workers int, progress func(int)) error {
	var total, done int64
	for _, job := range files {
		total += job.meta.Size
	}
	if total <= 0 || workers < 1 {
		return errors.New("invalid content")
	}
	workers = min(len(files), workers)
	type result struct {
		size int64
		err  error
	}
	results := make(chan result, workers)
	var next atomic.Uint64
	var failed atomic.Bool
	var group sync.WaitGroup
	group.Add(workers)
	for range workers {
		go func() {
			defer group.Done()
			buf := make([]byte, 128*1024)
			for !failed.Load() {
				i := int(next.Add(1) - 1)
				if i >= len(files) {
					return
				}
				job := files[i]
				err := job.process(buf)
				if err != nil {
					failed.Store(true)
				}
				results <- result{job.meta.Size, err}
			}
		}()
	}
	go func() { group.Wait(); close(results) }()
	var first error
	// A percentage represents completed files weighted by bytes. Reserve 100
	// for the point at which all hashes, including empty files, were checked.
	count := 0
	for item := range results {
		if first == nil && item.err != nil {
			first = item.err
		}
		count++
		done += item.size
		if progress != nil && first == nil {
			percent := int(100 * done / total)
			if count != len(files) {
				percent = min(percent, 99)
			}
			progress(percent)
		}
	}
	return first
}

func imageWorkers() int { return min(6, runtime.GOMAXPROCS(0)) }

func extract(archive *zip.Reader, root string, index manifest, progress func(int)) error {
	files := make([]imageFile, 0, len(index))
	seen := make(map[string]bool, len(index))
	dirs := make(map[string]bool)
	// Check the complete name set before any file is written.
	for _, f := range archive.File {
		if f.Name == "file-index.json" {
			continue
		}
		item, ok := index[f.Name]
		name := filepath.FromSlash(f.Name)
		if !ok || seen[f.Name] || !filepath.IsLocal(name) || filepath.Clean(name) != name || filepath.ToSlash(name) != f.Name ||
			strings.Contains(name, ":") || !f.Mode().IsRegular() || item.Size < 0 || f.UncompressedSize64 != uint64(item.Size) {
			return errors.New("invalid entry")
		}
		seen[f.Name] = true
		dest := filepath.Join(root, name)
		dirs[filepath.Dir(dest)] = true
		files = append(files, imageFile{dest, item, f})
	}
	if len(files) != len(index) || !available(root) {
		return errors.New("invalid entry")
	}
	for dir := range dirs {
		if err := os.MkdirAll(dir, 0700); err != nil {
			return err
		}
		for p := dir; p != root; p = filepath.Dir(p) {
			if !available(p) || filepath.Dir(p) == p {
				return errors.New("invalid entry")
			}
		}
	}
	return processFiles(files, imageWorkers(), progress)
}

func verify(root string, index manifest) bool {
	return verifyWithProgress(root, index, nil)
}

func verifyWithProgress(root string, index manifest, progress func(int)) bool {
	expected := map[string]bool{root: true}
	for name := range index {
		dir := filepath.Dir(filepath.Join(root, filepath.FromSlash(name)))
		for !expected[dir] {
			if filepath.Dir(dir) == dir {
				return false
			}
			expected[dir] = true
			dir = filepath.Dir(dir)
		}
	}
	files := make([]imageFile, 0, len(index))
	err := filepath.WalkDir(root, func(p string, d os.DirEntry, e error) error {
		if e != nil || !available(p) {
			return errors.New("invalid local path")
		}
		if d.IsDir() {
			if !expected[p] {
				return errors.New("unexpected directory")
			}
			return nil
		}
		rel, e := filepath.Rel(root, p)
		if e != nil {
			return e
		}
		entry, ok := index[filepath.ToSlash(rel)]
		if !ok || !d.Type().IsRegular() {
			return errors.New("unexpected file")
		}
		files = append(files, imageFile{p, entry, nil})
		return nil
	})
	return err == nil && len(files) == len(index) && processFiles(files, imageWorkers(), progress) == nil
}

// A Windows directory handle pins the ID before extraction starts. Lstat
// alone can defer the identity lookup until after another process has run.
func runtimeDirectory(path string) (os.FileInfo, error) {
	if !available(path) {
		return nil, errors.New("profile path unavailable")
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.IsDir() {
		return nil, errors.New("profile path unavailable")
	}
	return info, nil
}

func runtimeBusy(err error) bool {
	return errors.Is(err, syscall.ERROR_ACCESS_DENIED) || errors.Is(err, syscall.Errno(32)) ||
		errors.Is(err, syscall.Errno(33)) || errors.Is(err, syscall.Errno(1224))
}

// A local scan can keep a just-written DLL open for several seconds. A
// concurrent launcher may also finish first. Only use a complete image.
func publishRuntime(tmp, dest string, created os.FileInfo, index manifest) error {
	var err error
	for _, delay := range [...]int{0, 80, 160, 320, 640, 1000, 1500, 2000, 2500} {
		if delay != 0 {
			time.Sleep(time.Duration(delay) * time.Millisecond)
		}
		if _, statErr := os.Lstat(dest); statErr == nil {
			if verify(dest, index) {
				return nil
			}
			return errors.New("invalid cache")
		} else if !os.IsNotExist(statErr) {
			return statErr
		}
		actual, statErr := runtimeDirectory(tmp)
		if runtimeBusy(statErr) {
			err = statErr
			continue
		}
		if statErr != nil || !os.SameFile(created, actual) {
			return errors.New("invalid cache")
		}
		if delay != 0 && !verify(tmp, index) {
			err = errors.New("invalid cache")
			continue
		}
		err = os.Rename(tmp, dest)
		if err == nil || verify(dest, index) {
			return nil
		}
		if !runtimeBusy(err) {
			break
		}
	}
	return err
}

func prepare(s *startup) (string, error) {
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
		if verifyWithProgress(dest, index, func(value int) { s.report("正在校验本机组件", value) }) {
			return dest, nil
		}
		return "", errors.New("invalid cache")
	}
	progress := func(value int) { s.report("首次启动，正在准备组件", value) }
	tmp, e := os.MkdirTemp(container, "initializing-")
	if e != nil {
		return "", e
	}
	created, statErr := runtimeDirectory(tmp)
	if statErr != nil {
		return "", statErr
	}
	defer func() {
		// Never follow reparse points or clean any other version, profile or user files.
		actual, resolveErr := filepath.EvalSymlinks(tmp)
		current, err := runtimeDirectory(tmp)
		if err == nil && resolveErr == nil && os.SameFile(created, current) && available(tmp) &&
			filepath.IsAbs(actual) && strings.EqualFold(actual, tmp) && strings.EqualFold(filepath.Dir(actual), container) &&
			strings.HasPrefix(filepath.Base(actual), "initializing-") {
			os.RemoveAll(tmp)
		}
	}()
	if e = extract(archive, tmp, index, progress); e != nil {
		return "", e
	}
	s.report("正在完成首次配置…", -1)
	if err := publishRuntime(tmp, dest, created, index); err != nil {
		return "", err
	}
	return dest, nil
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
	status := startup{enabled: !test, since: time.Now()}
	root, e := prepare(&status)
	if e != nil {
		status.close()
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
	if e = cmd.Start(); e == nil {
		status.waitForWindow(cmd.Process.Pid)
		status.close()
		e = cmd.Wait()
	}
	if e != nil {
		status.close()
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
