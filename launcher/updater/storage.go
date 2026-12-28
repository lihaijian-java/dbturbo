package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
)

func samePath(a, b string) bool {
	if runtime.GOOS == "windows" {
		return strings.EqualFold(a, b)
	}
	return a == b
}

func ordinary(path string, dir bool) bool {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return false
	}
	info, err := os.Lstat(path)
	if err != nil || info.Mode()&os.ModeSymlink != 0 || info.IsDir() != dir || (!dir && !info.Mode().IsRegular()) {
		return false
	}
	real, err := filepath.EvalSymlinks(path)
	return err == nil && samePath(real, path)
}

func folder(root, target, hash string) (string, error) {
	if _, ok := parseVersion(target); !ok || !digestRE.MatchString(hash) {
		return "", badVersion
	}
	if !ordinary(root, true) {
		return "", access
	}
	for _, name := range []string{"SqlRestoreKit", "updates"} {
		root = filepath.Join(root, name)
		if err := os.Mkdir(root, 0700); err != nil && !os.IsExist(err) {
			return "", access
		}
		if !ordinary(root, true) {
			return "", access
		}
	}
	return filepath.Join(root, "v"+target+"-"+hash[:16]), nil
}

func regularInput(path string, maximum int64) (*os.File, error) {
	if !ordinary(path, false) {
		return nil, access
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, access
	}
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > maximum {
		file.Close()
		return nil, badPackage
	}
	return file, nil
}

type progressFunc func(int64, int64)

func transfer(ctx context.Context, src io.Reader, dst io.Writer, item asset, report progressFunc) error {
	if item.Size <= 0 || item.Size > maxSize {
		return badPackage
	}
	h := sha256.New()
	reader := io.LimitReader(src, item.Size+1)
	buf := make([]byte, 256<<10)
	var n int64
	last := time.Time{}
	for {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		size, err := reader.Read(buf)
		if size > 0 {
			n += int64(size)
			if n > item.Size {
				return badPackage
			}
			if count, writeErr := dst.Write(buf[:size]); writeErr != nil || count != size {
				return access
			}
			h.Write(buf[:size])
			if report != nil && (time.Since(last) >= 150*time.Millisecond || n == item.Size) {
				report(n, item.Size)
				last = time.Now()
			}
		}
		if err == io.EOF {
			break
		}
		if err != nil {
			return offline
		}
	}
	if n != item.Size || hex.EncodeToString(h.Sum(nil)) != item.SHA {
		return badPackage
	}
	return ctx.Err()
}

// Validate again at install time. A cached directory is never an authority.
func cached(ctx context.Context, path, target, expected, native, key string) (asset, error) {
	var none asset
	if !ordinary(path, true) {
		return none, access
	}
	m, err := regularInput(filepath.Join(path, manifestFile), 4096)
	if err != nil {
		return none, err
	}
	raw, err := io.ReadAll(io.LimitReader(m, 4097))
	m.Close()
	if err != nil {
		return none, access
	}
	assets, err := verifyManifest(raw, target, key)
	if err != nil {
		return none, err
	}
	item, ok := assets[native]
	if !ok || item.SHA != expected {
		return none, badPackage
	}
	src, err := regularInput(filepath.Join(path, native), item.Size)
	if err != nil {
		return none, err
	}
	defer src.Close()
	return item, transfer(ctx, src, io.Discard, item, nil)
}

// A corrupt cached download must not make a future retry impossible. Only
// move the helper's own recognized files, on an explicit new download.
func knownCache(dir, native string) bool {
	if !ordinary(dir, true) {
		return false
	}
	items, err := os.ReadDir(dir)
	if err != nil || len(items) > 2 {
		return false
	}
	for _, item := range items {
		if (item.Name() != native && item.Name() != manifestFile) || !ordinary(filepath.Join(dir, item.Name()), false) {
			return false
		}
	}
	return true
}

func isolateCache(dir, native string) error {
	if !knownCache(dir, native) {
		return access
	}
	tmp, err := os.MkdirTemp(filepath.Dir(dir), ".invalid-")
	if err != nil {
		return access
	}
	if os.Rename(dir, filepath.Join(tmp, "previous")) != nil {
		os.Remove(tmp)
		return access
	}
	return nil
}

func checkFile(path string, item asset) error {
	f, err := regularInput(path, item.Size)
	if err != nil {
		return err
	}
	defer f.Close()
	return transfer(context.Background(), f, io.Discard, item, nil)
}

func writeNew(ctx context.Context, path string, src io.Reader, item asset, report progressFunc) error {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return access
	}
	err = transfer(ctx, src, f, item, report)
	if err == nil && f.Sync() != nil {
		err = access
	}
	if f.Close() != nil && err == nil {
		err = access
	}
	return err
}

// Pin the directory ID before writing files. On Windows Lstat can defer
// looking up a file ID, so obtain the identity from an open handle.
func downloadDirectory(path string) (os.FileInfo, error) {
	if !ordinary(path, true) {
		return nil, access
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, access
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.IsDir() {
		return nil, access
	}
	return info, nil
}

func sameDownloadDirectory(path string, original os.FileInfo) bool {
	info, err := downloadDirectory(path)
	return err == nil && os.SameFile(original, info)
}

// A newly written executable can briefly block the directory rename on
// Windows. Never retry network, signature, content or destination errors.
func cacheBusy(err error) bool {
	return runtime.GOOS == "windows" && (errors.Is(err, os.ErrPermission) ||
		errors.Is(err, syscall.Errno(32)) || errors.Is(err, syscall.Errno(33)))
}

func recheckDownload(ctx context.Context, dir string, r release) error {
	statement, err := regularInput(filepath.Join(dir, manifestFile), 4096)
	if err != nil {
		return err
	}
	raw, err := io.ReadAll(io.LimitReader(statement, 4097))
	statement.Close()
	if err != nil || !bytes.Equal(raw, r.Statement) {
		return badManifest
	}
	f, err := regularInput(filepath.Join(dir, r.Package.Name), r.Package.Size)
	if err != nil {
		return err
	}
	defer f.Close()
	return transfer(ctx, f, io.Discard, r.Package, nil)
}

func publishDownload(ctx context.Context, dir, dest string, original os.FileInfo, r release) error {
	for _, ms := range [...]int{0, 80, 160, 320, 640, 1000, 1500} {
		if ms != 0 {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(time.Duration(ms) * time.Millisecond):
			}
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if !sameDownloadDirectory(dir, original) || !knownCache(dir, r.Package.Name) {
			return access
		}
		if ms != 0 {
			if err := recheckDownload(ctx, dir, r); err != nil {
				return err
			}
		}
		if _, err := os.Lstat(dest); !os.IsNotExist(err) {
			return access
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		err := os.Rename(dir, dest)
		if err == nil {
			return nil
		}
		if !cacheBusy(err) {
			return access
		}
	}
	return access
}

func fetchPackage(ctx context.Context, get fetcher, r release, dest string, report progressFunc) error {
	if _, err := os.Lstat(dest); !errors.Is(err, os.ErrNotExist) {
		return access
	}
	base := filepath.Dir(dest)
	if !ordinary(base, true) {
		return access
	}
	tmp, err := os.MkdirTemp(base, ".download-")
	if err != nil {
		return access
	}
	original, err := downloadDirectory(tmp)
	if err != nil {
		return err
	}
	part := filepath.Join(tmp, r.Package.Name)
	statement := filepath.Join(tmp, manifestFile)
	published := false
	defer func() {
		if !published && sameDownloadDirectory(tmp, original) {
			os.Remove(part)
			os.Remove(statement)
			os.Remove(tmp)
		}
	}()
	ctx, cancel := context.WithTimeout(ctx, 30*time.Minute)
	defer cancel()
	src, err := get(ctx, downloads+r.Version+"/"+r.Package.Name)
	if err != nil {
		return err
	}
	defer src.Close()
	watchdog := time.AfterFunc(70*time.Second, cancel)
	defer watchdog.Stop()
	err = writeNew(ctx, part, src, r.Package, func(done, total int64) {
		watchdog.Reset(70 * time.Second)
		if report != nil {
			report(done, total)
		}
	})
	if err != nil {
		return err
	}
	if os.WriteFile(statement, r.Statement, 0600) != nil {
		return access
	}
	if err := publishDownload(ctx, tmp, dest, original, r); err != nil {
		return err
	}
	published = true
	return nil
}
