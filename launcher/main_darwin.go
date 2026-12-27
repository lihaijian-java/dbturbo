// The bundle stays read-only. No PATH lookups or terminal are required.
package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

func launch() error {
	self, err := os.Executable()
	if err != nil {
		return err
	}
	real, err := filepath.EvalSymlinks(self)
	if err != nil {
		return err
	}
	root := filepath.Clean(filepath.Join(filepath.Dir(real), "..", "Resources"))
	python := filepath.Join(root, "python", "bin", "python3.11")
	script := filepath.Join(root, "scripts", "desktop.py")
	args := []string{python, "-I", "-S", "-B", "-X", "utf8", script}
	if len(os.Args) == 2 && os.Args[1] == "--self-test" {
		args = append(args, os.Args[1])
	} else if len(os.Args) == 3 && os.Args[1] == "--update-check" {
		args = append(args, os.Args[1:]...)
	}
	for _, value := range os.Environ() {
		name, _, _ := strings.Cut(value, "=")
		upper := strings.ToUpper(name)
		for _, prefix := range []string{"JAVA_", "JDK_JAVA", "_JAVA_", "CLASSPATH", "PYTHON", "DYLD_", "QT_", "QML", "SQLRK_", "OB_RESTORE_"} {
			if strings.HasPrefix(upper, prefix) {
				os.Unsetenv(name)
			}
		}
	}
	os.Setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
	if err = os.Chdir(root); err != nil {
		return err
	}
	return syscall.Exec(python, args, os.Environ())
}
func main() {
	if launch() != nil {
		if len(os.Args) == 1 {
			exec.Command("/usr/bin/osascript", "-e", "display alert \"DBTurbo · 数据库快传助手\" message \"无法加载应用内置环境。请解压完整应用，并确认系统架构匹配。\" as critical").Run()
		}
		os.Exit(1)
	}
}
