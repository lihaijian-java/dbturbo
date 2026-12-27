package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

type pending struct {
	parent                     int
	source, stage, dir, backup string
	original, created          os.FileInfo
	files                      bundleFiles
}

func (p *pending) cleanup() {
	info, err := os.Lstat(p.dir)
	if err == nil && p.created != nil && os.SameFile(info, p.created) && ordinary(p.dir, true) &&
		filepath.Dir(p.dir) == filepath.Dir(p.source) && strings.HasPrefix(filepath.Base(p.dir), ".dbturbo-") {
		// Only the unique, newly created staging directory. The backup lives outside it.
		os.RemoveAll(p.dir)
	}
}

func prepare(ctx context.Context, src string, item asset, target string) (*pending, error) {
	helper, err := os.Executable()
	if err != nil {
		return nil, notInstalled
	}
	helper, err = filepath.EvalSymlinks(helper)
	if err != nil || !ordinary(helper, false) {
		return nil, notInstalled
	}
	app := filepath.Clean(filepath.Join(filepath.Dir(helper), "../../.."))
	if filepath.Base(app) != "DBTurbo.app" || helper != filepath.Join(app, "Contents/Resources/assets/updater") ||
		!ordinary(app, true) || strings.Contains(app, "/AppTranslocation/") || os.Getppid() <= 1 {
		return nil, notInstalled
	}
	p := &pending{parent: os.Getppid(), source: app}
	p.original, err = os.Lstat(app)
	if err != nil {
		return nil, notInstalled
	}
	p.dir, err = os.MkdirTemp(filepath.Dir(app), ".dbturbo-")
	if err != nil {
		return nil, notInstalled
	}
	p.created, err = os.Lstat(p.dir)
	if err != nil {
		return nil, access
	}
	ok := false
	defer func() {
		if !ok {
			p.cleanup()
		}
	}()
	p.backup = filepath.Join(filepath.Dir(app), "DBTurbo.before-"+version+"-"+strings.TrimPrefix(filepath.Base(p.dir), ".dbturbo-")+".app")
	p.stage = filepath.Join(p.dir, "DBTurbo.app")
	p.files = make(bundleFiles)
	if err = unpackApp(ctx, src, p.dir, item, p.files); err != nil {
		return nil, err
	}
	if phase("testing") != nil {
		return nil, access
	}
	timeout, cancel := context.WithTimeout(ctx, 180*time.Second)
	defer cancel()
	if exec.CommandContext(timeout, "/usr/bin/codesign", "--verify", "--deep", "--strict", p.stage).Run() != nil {
		return nil, failedProbe
	}
	if exec.CommandContext(timeout, filepath.Join(p.stage, "Contents/MacOS/DBTurbo"), "--update-check", target).Run() != nil {
		return nil, failedProbe
	}
	ok = true
	return p, nil
}

func (p *pending) replace() error {
	deadline := time.Now().Add(45 * time.Second)
	for syscall.Kill(p.parent, 0) != syscall.ESRCH {
		if time.Now().After(deadline) {
			return notInstalled
		}
		time.Sleep(100 * time.Millisecond)
	}
	info, err := os.Lstat(p.source)
	if err != nil || !os.SameFile(p.original, info) || !ordinary(p.source, true) || !ordinary(p.stage, true) {
		return notInstalled
	}
	if _, err = os.Lstat(p.backup); !os.IsNotExist(err) {
		return access
	}
	if err = p.files.verify(p.dir); err != nil {
		return err
	}
	if os.Rename(p.source, p.backup) != nil {
		return access
	}
	if os.Rename(p.stage, p.source) != nil {
		os.Rename(p.backup, p.source)
		return access
	}
	if exec.Command("/usr/bin/open", "-n", p.source).Run() != nil {
		if os.Rename(p.source, p.stage) == nil {
			os.Rename(p.backup, p.source)
		}
		return failedProbe
	}
	return nil
}

func notifyFailure() {
	exec.Command("/usr/bin/osascript", "-e", "display alert \"DBTurbo\" message \"更新未完成。请检查应用目录和旧版备份。用户连接与任务未被替换。\" as critical").Run()
}
