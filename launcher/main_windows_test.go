package main

import (
	"archive/zip"
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func preparedImage(t *testing.T) (string, string, os.FileInfo, manifest) {
	t.Helper()
	root := t.TempDir()
	temp, final := filepath.Join(root, "initializing-test"), filepath.Join(root, "ready")
	if err := os.Mkdir(temp, 0700); err != nil {
		t.Fatal(err)
	}
	original, err := runtimeDirectory(temp)
	if err != nil {
		t.Fatal(err)
	}
	data := []byte("verified")
	if err := os.WriteFile(filepath.Join(temp, "module.bin"), data, 0600); err != nil {
		t.Fatal(err)
	}
	return temp, final, original, manifest{"module.bin": {Hash: digest(data), Size: int64(len(data))}}
}

func TestRuntimeWaitsForLongScan(t *testing.T) {
	temp, final, created, index := preparedImage(t)
	// The previous retry loop made its last attempt after only 2.24 seconds.
	handle, err := os.Open(temp)
	if err != nil {
		t.Fatal(err)
	}
	defer handle.Close()
	if err := os.Rename(temp, final); !runtimeBusy(err) {
		t.Fatal("expected an actual Windows sharing conflict", err)
	}
	timer := time.AfterFunc(3100*time.Millisecond, func() { handle.Close() })
	defer timer.Stop()
	if err := publishRuntime(temp, final, created, index); err != nil {
		t.Fatal(err)
	}
	if !verify(final, index) {
		t.Fatal("unverified runtime")
	}
}

func TestRuntimeRejectsDirectorySwap(t *testing.T) {
	temp, final, created, index := preparedImage(t)
	if os.Rename(temp, temp+".old") != nil || os.Mkdir(temp, 0700) != nil ||
		os.WriteFile(filepath.Join(temp, "module.bin"), []byte("verified"), 0600) != nil {
		t.Fatal("replace staging directory")
	}
	if err := publishRuntime(temp, final, created, index); err == nil {
		t.Fatal("accepted different source directory")
	}
	if _, err := os.Lstat(final); !os.IsNotExist(err) {
		t.Fatal("unexpected target", err)
	}
}

func TestRuntimeChecksOtherLauncher(t *testing.T) {
	for _, data := range []string{"verified", "modified"} {
		t.Run(data, func(t *testing.T) {
			temp, final, created, index := preparedImage(t)
			name := filepath.Join(final, "module.bin")
			if os.Mkdir(final, 0700) != nil || os.WriteFile(name, []byte(data), 0600) != nil {
				t.Fatal("create competing image")
			}
			err := publishRuntime(temp, final, created, index)
			if (err == nil) != (data == "verified") {
				t.Fatal("wrong verification result", err)
			}
			content, err := os.ReadFile(name)
			if err != nil || string(content) != data {
				t.Fatal("existing runtime changed", err)
			}
		})
	}
}

func TestParallelRuntime(t *testing.T) {
	var data bytes.Buffer
	writer := zip.NewWriter(&data)
	index := manifest{}
	for i := 0; i < 120; i++ {
		name := fmt.Sprintf("qt/%02d/chunk-%d", i%5, i)
		content := bytes.Repeat([]byte{byte(i)}, i*1024)
		f, err := writer.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err = f.Write(content); err != nil {
			t.Fatal(err)
		}
		index[name] = record{digest(content), int64(len(content))}
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	archive, err := zip.NewReader(bytes.NewReader(data.Bytes()), int64(data.Len()))
	if err != nil {
		t.Fatal(err)
	}
	root := t.TempDir()
	last := 0
	progress := func(value int) {
		if value < last || value > 100 {
			t.Fatalf("progress %d -> %d", last, value)
		}
		last = value
	}
	if err := extract(archive, root, index, progress); err != nil || last != 100 {
		t.Fatal(err, last)
	}
	last = 0
	if !verifyWithProgress(root, index, progress) || last != 100 {
		t.Fatal("hash pass did not complete")
	}
	if extract(archive, root, index, nil) == nil {
		t.Fatal("overwrote an existing image")
	}
	extra := filepath.Join(root, "unexpected")
	if err := os.Mkdir(extra, 0700); err != nil || verify(root, index) {
		t.Fatal("extra directory", err)
	}
	if err := os.Remove(extra); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(extra, []byte("x"), 0600); err != nil || verify(root, index) {
		t.Fatal("extra file", err)
	}
	if err := os.Remove(extra); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "qt", "01", "chunk-1"), make([]byte, 1024), 0600); err != nil || verify(root, index) {
		t.Fatal("same size tamper", err)
	}
	if err := os.Remove(filepath.Join(root, "qt", "01", "chunk-1")); err != nil || verify(root, index) {
		t.Fatal("missing file", err)
	}
	name := "qt/01/chunk-1"
	index[name] = record{digest(nil), 1024}
	last = 0
	if extract(archive, t.TempDir(), index, progress) == nil || last == 100 {
		t.Fatal("bad checksum accepted")
	}
}

func TestRejectUnsafeRuntimeNames(t *testing.T) {
	for _, name := range []string{"../escape", "dir/../other", "bad:stream", "dir\\escape", "ok"} {
		var data bytes.Buffer
		writer := zip.NewWriter(&data)
		index := manifest{}
		for _, entry := range []string{"ok", name} {
			f, err := writer.Create(entry)
			if err != nil {
				t.Fatal(err)
			}
			if _, err = f.Write([]byte("x")); err != nil {
				t.Fatal(err)
			}
			index[entry] = record{digest([]byte("x")), 1}
		}
		if err := writer.Close(); err != nil {
			t.Fatal(err)
		}
		archive, err := zip.NewReader(bytes.NewReader(data.Bytes()), int64(data.Len()))
		if err != nil {
			continue
		}
		root := t.TempDir()
		if extract(archive, root, index, nil) == nil {
			t.Fatal("unexpected entry accepted", name)
		}
		if files, err := os.ReadDir(root); err != nil || len(files) != 0 {
			t.Fatal("partial output", name)
		}
	}
}
