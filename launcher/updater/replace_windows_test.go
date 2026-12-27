package main

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestReplaceKeepsPreviousFile(t *testing.T) {
	tmp := t.TempDir()
	main := filepath.Join(tmp, "测试.bin")
	next := filepath.Join(tmp, "next.bin")
	backup := filepath.Join(tmp, "previous.bin")
	if os.WriteFile(main, []byte("old"), 0600) != nil || os.WriteFile(next, []byte("new"), 0600) != nil {
		t.Fatal("setup")
	}
	check := func(name, want string) {
		data, err := os.ReadFile(name)
		if err != nil || string(data) != want {
			t.Fatalf("%s: %s, %v", name, data, err)
		}
	}
	if err := replaceFile(main, next, backup); err != nil {
		t.Fatal(err)
	}
	check(main, "new")
	check(backup, "old")
	if err := replaceFile(main, backup, next); err != nil {
		t.Fatal(err)
	}
	check(main, "old")
	check(next, "new")
}

func setupPendingFile(t *testing.T) *pending {
	t.Helper()
	d := t.TempDir()
	p := &pending{
		source: filepath.Join(d, "DBTurbo.exe"),
		stage:  filepath.Join(d, "new.exe"),
		backup: filepath.Join(d, "previous.exe"),
		item:   asset{Name: "new.exe", Size: 3, SHA: hashBytes([]byte("new"))},
	}
	if os.WriteFile(p.source, []byte("old"), 0600) != nil || os.WriteFile(p.stage, []byte("new"), 0600) != nil {
		t.Fatal("create test files")
	}
	var err error
	p.original, err = currentImage(p.source)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func TestWindowsUpdateWaitsForFileRelease(t *testing.T) {
	p := setupPendingFile(t)
	// A read handle without FILE_SHARE_DELETE prevents ReplaceFileW.
	f, err := os.Open(p.source)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if err = replaceFile(p.source, p.stage, p.backup); !transientReplace(err) {
		t.Fatalf("expected a transient conflict with a real open handle, got %v", err)
	}
	timer := time.AfterFunc(160*time.Millisecond, func() { f.Close() })
	defer timer.Stop()
	if err = p.promote(); err != nil {
		t.Fatal(err)
	}
	if err = checkFile(p.source, p.item); err != nil || !sameImage(p.backup, p.original) {
		t.Fatal("incorrect installation or backup", err)
	}
}

func TestWindowsUpdateRejectsChangedInputs(t *testing.T) {
	for _, name := range []string{"source", "stage", "backup"} {
		t.Run(name, func(t *testing.T) {
			p := setupPendingFile(t)
			switch name {
			case "source":
				// Same bytes and timestamp, different file identity.
				if err := os.Rename(p.source, p.source+".moved"); err != nil {
					t.Fatal(err)
				}
				if os.WriteFile(p.source, []byte("old"), 0600) != nil ||
					os.Chtimes(p.source, p.original.ModTime(), p.original.ModTime()) != nil {
					t.Fatal("replace source")
				}
			case "stage":
				if err := os.WriteFile(p.stage, []byte("bad"), 0600); err != nil {
					t.Fatal(err)
				}
			case "backup":
				if err := os.WriteFile(p.backup, []byte("keep"), 0600); err != nil {
					t.Fatal(err)
				}
			}
			if p.promote() == nil {
				t.Fatal("unexpected replacement")
			}
			if data, err := os.ReadFile(p.source); err != nil || string(data) != "old" {
				t.Fatal("original changed")
			}
			if name == "backup" {
				if data, err := os.ReadFile(p.backup); err != nil || string(data) != "keep" {
					t.Fatal("existing backup overwritten")
				}
			}
		})
	}
}
