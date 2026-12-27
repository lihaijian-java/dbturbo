package main

import (
	"archive/zip"
	"context"
	"crypto/sha256"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

type bundleFile struct {
	size       int64
	hash       [sha256.Size]byte
	executable bool
}
type bundleFiles map[string]bundleFile

// Recheck the actual tree after the new application's startup test and the
// original GUI's exit. A local ad-hoc signature alone does not bind it to
// the archive selected by the user.
func (files bundleFiles) verify(dir string) error {
	if len(files) == 0 || !ordinary(dir, true) {
		return badPackage
	}
	n := 0
	buffer := make([]byte, 128<<10)
	err := filepath.WalkDir(filepath.Join(dir, "DBTurbo.app"), func(path string, entry os.DirEntry, walkErr error) error {
		if walkErr != nil || entry.Type()&os.ModeSymlink != 0 {
			return badPackage
		}
		if entry.IsDir() {
			return nil
		}
		name, err := filepath.Rel(dir, path)
		record, exists := files[filepath.ToSlash(name)]
		if err != nil || !exists || !entry.Type().IsRegular() {
			return badPackage
		}
		input, err := os.Open(path)
		if err != nil {
			return access
		}
		defer input.Close()
		info, err := input.Stat()
		if err != nil || !info.Mode().IsRegular() || info.Size() != record.size ||
			(runtime.GOOS == "darwin" && (info.Mode()&0111 != 0) != record.executable) {
			return badPackage
		}
		h := sha256.New()
		copied, err := io.CopyBuffer(h, io.LimitReader(input, record.size+1), buffer)
		if err != nil || copied != record.size || [sha256.Size]byte(h.Sum(nil)) != record.hash {
			return badPackage
		}
		n++
		return nil
	})
	if err != nil || n != len(files) {
		return badPackage
	}
	return nil
}

// Extract only ordinary files of a known DBTurbo app. The same open descriptor
// is used for size/hash verification and extraction.
func unpackApp(ctx context.Context, archive, dir string, item asset, files bundleFiles) error {
	if files == nil || len(files) != 0 {
		return badPackage
	}
	file, err := regularInput(archive, item.Size)
	if err != nil {
		return err
	}
	defer file.Close()
	if err = transfer(ctx, file, io.Discard, item, nil); err != nil {
		return err
	}
	r, err := zip.NewReader(file, item.Size)
	if err != nil || len(r.File) == 0 || len(r.File) > 60000 {
		return badPackage
	}
	if !ordinary(dir, true) {
		return access
	}
	seen := make(map[string]bool)
	var total uint64
	const prefix = "DBTurbo.app/Contents/"
	for _, part := range r.File {
		name := part.Name
		key := strings.ToLower(name)
		if !strings.HasPrefix(name, prefix) || strings.ContainsAny(name, ":\\\x00") ||
			!filepath.IsLocal(name) || filepath.ToSlash(filepath.Clean(name)) != name ||
			seen[key] || !part.Mode().IsRegular() || part.UncompressedSize64 > maxSize {
			return badPackage
		}
		seen[key] = true
		total += part.UncompressedSize64
		if total > 3<<30 {
			return badPackage
		}
	}
	for _, name := range []string{"Info.plist", "MacOS/DBTurbo", "Resources/assets/updater", "_CodeSignature/CodeResources"} {
		if !seen[strings.ToLower(prefix+name)] {
			return badPackage
		}
	}
	for _, part := range r.File {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		dst := filepath.Join(dir, part.Name)
		parent := filepath.Dir(dst)
		if os.MkdirAll(parent, 0755) != nil || !ordinary(parent, true) {
			return access
		}
		source, err := part.Open()
		if err != nil {
			return badPackage
		}
		mode := os.FileMode(0644)
		if part.Mode()&0111 != 0 {
			mode = 0755
		}
		out, err := os.OpenFile(dst, os.O_CREATE|os.O_EXCL|os.O_WRONLY, mode)
		if err != nil {
			source.Close()
			return access
		}
		h := sha256.New()
		n, err := io.Copy(io.MultiWriter(out, h), io.LimitReader(source, int64(part.UncompressedSize64)+1))
		closeErr := out.Close()
		source.Close()
		if closeErr != nil {
			return access
		}
		if err != nil || uint64(n) != part.UncompressedSize64 {
			return badPackage
		}
		files[part.Name] = bundleFile{size: n, hash: [sha256.Size]byte(h.Sum(nil)), executable: mode&0111 != 0}
	}
	return nil
}
