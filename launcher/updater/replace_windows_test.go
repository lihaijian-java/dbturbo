package main

import (
	"context"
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

func lockedCacheDownload(t *testing.T) (string, string, os.FileInfo, release, *os.File) {
	t.Helper()
	fixture := sample(t)
	r, err := latest(context.Background(), fixture.backend(nil), "1.0.0", packageNames[0], fixture.key)
	if err != nil {
		t.Fatal(err)
	}
	base := t.TempDir()
	tmp, dest := filepath.Join(base, ".download-test"), filepath.Join(base, "final")
	if os.Mkdir(tmp, 0700) != nil ||
		os.WriteFile(filepath.Join(tmp, r.Package.Name), fixture.data, 0600) != nil ||
		os.WriteFile(filepath.Join(tmp, manifestFile), r.Statement, 0600) != nil {
		t.Fatal("stage")
	}
	original, err := downloadDirectory(tmp)
	if err != nil {
		t.Fatal(err)
	}
	lock, err := os.Open(tmp)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { lock.Close() })
	if err := os.Rename(tmp, dest); !cacheBusy(err) {
		t.Fatalf("expected sharing conflict for a held directory, got %v", err)
	}
	return tmp, dest, original, r, lock
}

func TestWindowsDownloadWaitsForDirectoryRelease(t *testing.T) {
	tmp, dest, original, r, lock := lockedCacheDownload(t)
	unlock := time.AfterFunc(130*time.Millisecond, func() { lock.Close() })
	defer unlock.Stop()
	if err := publishDownload(context.Background(), tmp, dest, original, r); err != nil {
		t.Fatal(err)
	}
	if !sameDownloadDirectory(dest, original) || recheckDownload(context.Background(), dest, r) != nil {
		t.Fatal("incomplete cache")
	}
}

func TestWindowsDownloadStopsWhileBlocked(t *testing.T) {
	tmp, dest, original, r, _ := lockedCacheDownload(t)
	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Millisecond)
	defer cancel()
	if err := publishDownload(ctx, tmp, dest, original, r); err != context.DeadlineExceeded {
		t.Fatal(err)
	}
	if _, err := os.Lstat(dest); !os.IsNotExist(err) || !sameDownloadDirectory(tmp, original) {
		t.Fatal("cancelled download was published")
	}
}

func TestWindowsDownloadRejectsConflicts(t *testing.T) {
	for _, test := range []string{"package", "manifest", "directory", "extra", "destination"} {
		t.Run(test, func(t *testing.T) {
			tmp, dest, original, r, lock := lockedCacheDownload(t)
			want := access
			switch test {
			case "package":
				if os.WriteFile(filepath.Join(tmp, r.Package.Name), make([]byte, r.Package.Size), 0600) != nil {
					t.Fatal("change package")
				}
				want = badPackage
			case "manifest":
				if os.WriteFile(filepath.Join(tmp, manifestFile), []byte("other"), 0600) != nil {
					t.Fatal("change manifest")
				}
				want = badManifest
			case "directory":
				lock.Close()
				if os.Rename(tmp, tmp+".old") != nil || os.Mkdir(tmp, 0700) != nil {
					t.Fatal("change directory")
				}
			case "extra":
				if os.WriteFile(filepath.Join(tmp, "other"), nil, 0600) != nil {
					t.Fatal("extra file")
				}
			case "destination":
				if os.Mkdir(dest, 0700) != nil || os.WriteFile(filepath.Join(dest, "keep"), []byte("ok"), 0600) != nil {
					t.Fatal("destination")
				}
			}
			if err := publishDownload(context.Background(), tmp, dest, original, r); err != want {
				t.Fatalf("unexpected result: %v, want %v", err, want)
			}
			if test == "destination" {
				if raw, err := os.ReadFile(filepath.Join(dest, "keep")); err != nil || string(raw) != "ok" {
					t.Fatal("changed existing cache")
				}
			} else if _, err := os.Lstat(dest); !os.IsNotExist(err) {
				t.Fatal("unexpected destination")
			}
		})
	}
}
