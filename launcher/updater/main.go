// DBTurbo's signed release client. It has no database access.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"time"
)

type event struct {
	Phase   string `json:"phase"`
	Version string `json:"version,omitempty"`
	SHA     string `json:"sha,omitempty"`
	Size    int64  `json:"size,omitempty"`
	Done    int64  `json:"done,omitempty"`
	Code    string `json:"code,omitempty"`
	Path    string `json:"path,omitempty"`
}

func send(e event) error   { return json.NewEncoder(os.Stdout).Encode(e) }
func phase(p string) error { return send(event{Phase: p}) }

var notInstalled = errors.New("location")
var failedProbe = errors.New("probe")

func run(ctx context.Context, args []string, commands <-chan string) error {
	if len(args) == 3 && args[0] == "install" {
		yes, err := newer(args[1], version)
		if err != nil || !yes || !digestRE.MatchString(args[2]) {
			return badVersion
		}
		return install(ctx, args[1], args[2], commands)
	}
	return releaseClient{version, nativePackage(), publicKey, github(), os.UserCacheDir, send}.receive(ctx, args)
}

// Background commands can only discover or stage a release. Installation
// requires a different invocation and a separate commit from the open dialog.
type releaseClient struct {
	version, native, key string
	get                  fetcher
	root                 func() (string, error)
	emit                 func(event) error
}

func (c releaseClient) receive(ctx context.Context, args []string) error {
	checking := len(args) == 1 && args[0] == "check"
	automatic := len(args) == 1 && args[0] == "auto"
	offlineOnly := len(args) == 3 && args[0] == "cached"
	if !checking && !automatic && !offlineOnly && (len(args) != 3 || args[0] != "download") {
		return badVersion
	}
	var r release
	var err error
	if offlineOnly {
		if ok, err := newer(args[1], c.version); err != nil || !ok || !digestRE.MatchString(args[2]) {
			return badVersion
		}
		r.Version = args[1]
		r.Package = asset{Name: c.native, SHA: args[2]}
	} else {
		if c.emit(event{Phase: "checking"}) != nil {
			return access
		}
		r, err = latest(ctx, c.get, c.version, c.native, c.key)
		if err != nil {
			return err
		}
		if r.Package.Name == "" {
			return c.emit(event{Phase: "current", Version: r.Version})
		}
		if !checking && !automatic && (args[1] != r.Version || args[2] != r.Package.SHA) {
			return badVersion
		}
	}
	root, err := c.root()
	if err != nil {
		return access
	}
	dest, err := folder(root, r.Version, r.Package.SHA)
	if err != nil {
		return err
	}
	result := event{Phase: "available", Version: r.Version, SHA: r.Package.SHA, Size: r.Package.Size}
	exists, damaged := false, false
	if _, err := os.Lstat(dest); err == nil {
		if c.emit(event{Phase: "verifying"}) != nil {
			return access
		}
		item, err := cached(ctx, dest, r.Version, r.Package.SHA, c.native, c.key)
		if err == nil {
			exists = true
			result.Size = item.Size
		} else if ctx.Err() != nil {
			return ctx.Err()
		} else if offlineOnly {
			return err
		} else if !knownCache(dest, r.Package.Name) {
			return access
		} else {
			damaged = true
			result.Code = "refresh"
		}
	} else if !os.IsNotExist(err) {
		return access
	}
	if !exists {
		if offlineOnly {
			return badPackage
		}
		if checking || (automatic && damaged) {
			return c.emit(result)
		}
		if damaged {
			if err := isolateCache(dest, r.Package.Name); err != nil {
				return err
			}
			result.Code = ""
		}
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if err := fetchPackage(ctx, c.get, r, dest, func(done, total int64) {
			c.emit(event{Phase: "downloading", Version: r.Version, Done: done, Size: total})
		}); err != nil {
			return err
		}
		if c.emit(event{Phase: "verifying"}) != nil {
			return access
		}
		if _, err = cached(ctx, dest, r.Version, r.Package.SHA, c.native, c.key); err != nil {
			return err
		}
	}
	result.Phase = "downloaded"
	result.Path = filepath.Join(dest, r.Package.Name)
	return c.emit(result)
}

func install(ctx context.Context, target, sha string, commands <-chan string) error {
	if phase("verifying") != nil {
		return access
	}
	root, err := os.UserCacheDir()
	if err != nil {
		return access
	}
	source, err := folder(root, target, sha)
	if err != nil {
		return err
	}
	item, err := cached(ctx, source, target, sha, nativePackage(), publicKey)
	if err != nil {
		return err
	}
	if phase("preparing") != nil {
		return access
	}
	plan, err := prepare(ctx, filepath.Join(source, item.Name), item, target)
	if err != nil {
		return err
	}
	defer plan.cleanup()
	if phase("ready") != nil {
		return access
	}
	// A closed pipe, an unacknowledged dialog or a cancelled operation must
	// leave the original application in place.
	select {
	case word := <-commands:
		if word != "commit" {
			return context.Canceled
		}
	case <-ctx.Done():
		return context.Canceled
	case <-time.After(45 * time.Second):
		return context.Canceled
	}
	if err := plan.replace(); err != nil {
		notifyFailure()
		return err
	}
	return nil
}

func main() {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	commands := make(chan string, 1)
	go func() {
		reader := bufio.NewReaderSize(os.Stdin, 64)
		line, err := reader.ReadSlice('\n')
		if err == nil && string(line) == "commit\n" {
			commands <- "commit"
		} else {
			cancel()
		}
	}()
	err := run(ctx, os.Args[1:], commands)
	if err != nil {
		code := "network"
		switch {
		case ctx.Err() != nil || errors.Is(err, context.Canceled):
			phase("cancelled")
			return
		case errors.Is(err, context.DeadlineExceeded):
			code = "network"
		case err == badRelease || err == badPackage || err == badManifest || err == badVersion ||
			err == access || err == noRelease || err == throttled || err == notInstalled || err == failedProbe:
			code = err.Error()
		}
		send(event{Phase: "error", Code: code})
		os.Exit(1)
	}
}
