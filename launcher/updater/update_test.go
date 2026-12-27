package main

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Never consult real repository data or use a publishing key in tests.
const nextTest = "2.3.4"

type example struct {
	details   releaseInfo
	raw, data []byte
	key       string
}

func sample(t *testing.T) example {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	pk, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	if err != nil {
		t.Fatal(err)
	}
	var no bool
	r := releaseInfo{Tag: "v" + nextTest, Draft: &no, Prerelease: &no}
	data := bytes.Repeat([]byte("data"), 1<<18)
	makeAsset := func(name string, raw []byte) assetInfo {
		return assetInfo{name, "sha256:" + hashBytes(raw), int64(len(raw)), "uploaded", downloads + nextTest + "/" + name}
	}
	text := "dbturbo/release/v1\nversion " + nextTest + "\n"
	for _, name := range packageNames {
		text += fmt.Sprintf("%s %d %s\n", hashBytes(data), len(data), name)
		r.Assets = append(r.Assets, makeAsset(name, data))
	}
	h := sha256.Sum256([]byte(text))
	sig, err := ecdsa.SignASN1(rand.Reader, key, h[:])
	if err != nil {
		t.Fatal(err)
	}
	raw := []byte(text + "signature " + base64.StdEncoding.EncodeToString(sig) + "\n")
	r.Assets = append(r.Assets, makeAsset(manifestFile, raw))
	return example{r, raw, data, base64.StdEncoding.EncodeToString(pk)}
}

func (f example) backend(errAPI error) fetcher {
	return func(ctx context.Context, endpoint string) (io.ReadCloser, error) {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		var p []byte
		switch endpoint {
		case releases:
			if errAPI != nil {
				return nil, errAPI
			}
			p, _ = json.Marshal(f.details)
		case latestLink:
			p = []byte(strings.TrimPrefix(f.details.Tag, "v"))
		case downloads + nextTest + "/" + manifestFile:
			p = f.raw
		case downloads + nextTest + "/" + packageNames[0]:
			p = f.data
		default:
			return nil, noRelease
		}
		return io.NopCloser(bytes.NewReader(p)), nil
	}
}

func TestVersionAndHost(t *testing.T) {
	for _, candidate := range []string{"2.3", "1.02.3", "2.0.0-rc.1", "65536.0.1", "3.4.-6", " 4.0.0", "2.3.4?q", "v2.3.4", "2.3.4\n", "2.3.4/.."} {
		if _, ok := parseVersion(candidate); ok {
			t.Fatalf("invalid version %q", candidate)
		}
	}
	for v, want := range map[string]bool{"2.10.0": true, "3.0.0": true, "2.9.1": true, "2.9.0": false, "2.8.17": false, "1.20.31": false} {
		got, err := newer(v, "2.9.0")
		if err != nil || got != want {
			t.Fatal(v, got, err)
		}
	}
	for _, s := range []string{"http://github.com", "https://github.com.example.org", "https://github.com:444/", "https://github.com@api.github.com/", "https://example.net/", "https://github.com/#bad", "file:///tmp/file"} {
		u, _ := url.Parse(s)
		if trustedURL(u) {
			t.Fatal("unexpected host", s)
		}
	}
	t.Setenv("HTTPS_PROXY", "")
	t.Setenv("https_proxy", "")
	req, _ := http.NewRequest(http.MethodGet, releases, nil)
	for _, s := range []string{"http://name@proxy.example.org", "http://proxy.example.org/path", "file:///tmp/x"} {
		if _, err := proxyFor(s, "")(req); err == nil {
			t.Fatal("unsafe proxy")
		}
	}
	proxy, err := proxyFor("http=localhost:80;https=127.0.0.1:8081", "")(req)
	if err != nil || proxy.Host != "127.0.0.1:8081" {
		t.Fatal("bad proxy")
	}
	if p, err := proxyFor("127.0.0.1:80", "*.github.com")(req); err != nil || p != nil {
		t.Fatal("bad proxy exception")
	}
}

func TestReleaseAndSignature(t *testing.T) {
	f := sample(t)
	for _, errAPI := range []error{nil, throttled, offline} {
		for _, name := range packageNames {
			r, err := latest(context.Background(), f.backend(errAPI), "1.0.0", name, f.key)
			if err != nil || r.Package.Name != name || r.Package.SHA != hashBytes(f.data) {
				t.Fatal(r.Package, err)
			}
		}
		for _, v := range []string{nextTest, "2.3.5"} {
			r, err := latest(context.Background(), f.backend(errAPI), v, packageNames[0], f.key)
			if err != nil || r.Package.Name != "" || r.Version != nextTest {
				t.Fatal(v, err)
			}
		}
		if _, err := latest(context.Background(), f.backend(errAPI), "1.0.0", packageNames[0], publicKey); err != badManifest {
			t.Fatal(err)
		}
	}
	for _, raw := range [][]byte{append(bytes.Clone(f.raw), '\n'), bytes.Replace(f.raw, []byte("1048576"), []byte("1048577"), 1),
		bytes.Replace(f.raw, []byte("windows"), []byte("macOS"), 1), f.raw[:len(f.raw)-4], bytes.Repeat([]byte{'x'}, 4097)} {
		if _, err := verifyManifest(raw, nextTest, f.key); err == nil {
			t.Fatal("accepted modified statement")
		}
	}
	for _, change := range []func(*example){
		func(f *example) { *f.details.Draft = true },
		func(f *example) { *f.details.Prerelease = true },
		func(f *example) { f.details.Draft = nil },
		func(f *example) { f.details.Assets[0].Digest = "" },
		func(f *example) { f.details.Assets[1].Size++ },
		func(f *example) { f.details.Assets[0].Address = "https://example.net/" },
		func(f *example) { f.details.Assets[3].State = "new" },
		func(f *example) { f.details.Assets = append(f.details.Assets, f.details.Assets[0]) },
		func(f *example) { f.details.Assets = f.details.Assets[:3] },
		func(f *example) { f.raw[59] ^= 1 },
	} {
		broken := sample(t)
		change(&broken)
		if _, err := latest(context.Background(), broken.backend(nil), "1.0.0", packageNames[0], broken.key); err == nil {
			t.Fatal("accepted invalid metadata")
		}
	}
	f.raw[78] ^= 1
	if _, err := latest(context.Background(), f.backend(throttled), "1.0.0", packageNames[0], f.key); err == nil {
		t.Fatal("unverified fallback")
	}
}

func TestDownloadAndInstallCache(t *testing.T) {
	f := sample(t)
	ctx := context.Background()
	tmp, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	r, err := latest(ctx, f.backend(nil), "1.0.0", packageNames[0], f.key)
	if err != nil {
		t.Fatal(err)
	}
	dest, err := folder(tmp, r.Version, r.Package.SHA)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = folder(tmp, "../1.0.0", r.Package.SHA); err == nil {
		t.Fatal("bad cache name")
	}
	checkEmpty := func() {
		files, err := os.ReadDir(filepath.Dir(dest))
		if err != nil || len(files) != 0 {
			t.Fatal("partial files", files, err)
		}
	}
	old := f.data
	for _, data := range [][]byte{old[:len(old)-1], append(bytes.Clone(old), '!'), append([]byte{'!'}, old[1:]...)} {
		f.data = data
		if err = fetchPackage(ctx, f.backend(nil), r, dest, nil); err != badPackage {
			t.Fatal(err)
		}
		checkEmpty()
	}
	f.data = old
	c, cancel := context.WithCancel(ctx)
	defer cancel()
	if err = fetchPackage(c, f.backend(nil), r, dest, func(a, b int64) { cancel() }); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	checkEmpty()
	var last int64
	if err = fetchPackage(ctx, f.backend(nil), r, dest, func(n, total int64) {
		if total != r.Package.Size || n < last || n > total {
			t.Fatal(n, total)
		}
		last = n
	}); err != nil || last != r.Package.Size {
		t.Fatal("download", err)
	}
	if err = fetchPackage(ctx, f.backend(nil), r, dest, nil); err == nil {
		t.Fatal("overwrote an existing path")
	}
	verify := func() error {
		_, err := cached(ctx, dest, r.Version, r.Package.SHA, packageNames[0], f.key)
		return err
	}
	if err = verify(); err != nil {
		t.Fatal("cache", err)
	}
	if _, err = cached(ctx, dest, r.Version, strings.Repeat("3", 64), packageNames[0], f.key); err == nil {
		t.Fatal("wrong digest")
	}
	if err = os.WriteFile(filepath.Join(dest, r.Package.Name), []byte("changed"), 0600); err != nil {
		t.Fatal(err)
	}
	if err = verify(); err == nil {
		t.Fatal("changed package")
	}
	if err = os.WriteFile(filepath.Join(dest, manifestFile), []byte("changed"), 0600); err != nil {
		t.Fatal(err)
	}
	if err = verify(); err != badManifest {
		t.Fatal("changed signature", err)
	}
	unknown := filepath.Join(dest, "unexpected")
	if os.WriteFile(unknown, []byte("private"), 0600) != nil || isolateCache(dest, r.Package.Name) == nil {
		t.Fatal("should not move an unknown cache")
	}
	if err := os.Remove(unknown); err != nil {
		t.Fatal(err)
	}
	if err := isolateCache(dest, r.Package.Name); err != nil {
		t.Fatal(err)
	}
	if err = fetchPackage(ctx, f.backend(nil), r, dest, nil); err != nil || verify() != nil {
		t.Fatal("could not retry a new download", err)
	}
}

func TestDailyDownloadAndOfflineLookup(t *testing.T) {
	f := sample(t)
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	var last event
	n := 0
	api := f.backend(nil)
	c := releaseClient{"1.4.0", packageNames[0], f.key, func(ctx context.Context, url string) (io.ReadCloser, error) {
		n++
		return api(ctx, url)
	}, func() (string, error) { return base, nil }, func(e event) error {
		last = e
		if e.Phase == "ready" || e.Phase == "preparing" {
			t.Fatal("no implicit installation")
		}
		return nil
	}}
	for _, cmd := range [][]string{{"auto", nextTest}, {"cached"}, {"install", nextTest, hashBytes(f.data)}, {"cached", "1.4.0", hashBytes(f.data)}} {
		if c.receive(ctx, cmd) != badVersion || n != 0 {
			t.Fatal("invalid background operation")
		}
	}
	if err := c.receive(ctx, []string{"auto"}); err != nil || last.Phase != "downloaded" || n != 3 {
		t.Fatal("expected one discovery, statement and package", err, last.Phase, n)
	}
	want := last
	if want.Version != nextTest || want.SHA != hashBytes(f.data) || want.Size != int64(len(f.data)) {
		t.Fatal("invalid notice")
	}
	if err := c.receive(ctx, []string{"auto"}); err != nil || last != want || n != 5 {
		t.Fatal("download should be reused", err, n)
	}
	local := []string{"cached", want.Version, want.SHA}
	last = event{}
	if err := c.receive(ctx, local); err != nil || last != want || n != 5 {
		t.Fatal("offline revalidation", err, n)
	}
	if err := os.WriteFile(want.Path, []byte("damaged"), 0600); err != nil {
		t.Fatal(err)
	}
	if c.receive(ctx, local) == nil || n != 5 {
		t.Fatal("accepted damaged local update")
	}
	if err := c.receive(ctx, []string{"auto"}); err != nil || last.Phase != "available" || last.Code != "refresh" || n != 7 {
		t.Fatal("repair requires confirmation", err)
	}
	if err := c.receive(ctx, []string{"download", want.Version, want.SHA}); err != nil || last != want || n != 10 {
		t.Fatal("explicit repair", err)
	}
	c.version = nextTest
	if err := c.receive(ctx, []string{"auto"}); err != nil || last.Phase != "current" || n != 11 {
		t.Fatal("already current or newer", err)
	}
	if c.receive(ctx, local) != badVersion || n != 11 {
		t.Fatal("old version after restart")
	}
}

func TestDailyRejectsInvalidStatementBeforePayload(t *testing.T) {
	f := sample(t)
	f.raw[0] ^= 1
	c := releaseClient{"1.4.0", packageNames[0], f.key, f.backend(nil), func() (string, error) {
		t.Fatal("must not create a destination")
		return "", access
	}, func(e event) error {
		if e.Phase != "checking" {
			t.Fatal("unexpected phase", e.Phase)
		}
		return nil
	}}
	if c.receive(context.Background(), []string{"auto"}) != badManifest {
		t.Fatal("invalid statement should not start downloads")
	}
}

func TestBundlePaths(t *testing.T) {
	root := "DBTurbo.app/Contents/"
	for _, extra := range []string{"Resources/ok", "../bad", "Resources/../bad", "Resources/a:b", "Resources/b\\c", "Resources/BLOCK", "Resources/block", "MacOS/DBTurbo", "resources/ASSETS/updater", "Resources/link"} {
		var b bytes.Buffer
		z := zip.NewWriter(&b)
		for _, part := range []string{"Info.plist", "MacOS/DBTurbo", "Resources/assets/updater", "_CodeSignature/CodeResources", "Resources/block", extra} {
			h := &zip.FileHeader{Name: root + part}
			h.SetMode(0755)
			if part == "Resources/link" {
				h.SetMode(0777 | os.ModeSymlink)
			}
			w, err := z.CreateHeader(h)
			if err != nil {
				t.Fatal(err)
			}
			if _, err = io.WriteString(w, "file"); err != nil {
				t.Fatal(err)
			}
		}
		if z.Close() != nil {
			t.Fatal("bad zip")
		}
		tmp, err := filepath.EvalSymlinks(t.TempDir())
		if err != nil {
			t.Fatal(err)
		}
		file := filepath.Join(tmp, "sample.zip")
		if err = os.WriteFile(file, b.Bytes(), 0600); err != nil {
			t.Fatal(err)
		}
		a := asset{"sample.zip", int64(b.Len()), hashBytes(b.Bytes())}
		files := make(bundleFiles)
		err = unpackApp(context.Background(), file, tmp, a, files)
		if (err == nil) != (extra == "Resources/ok") {
			t.Fatalf("path %q: %v", extra, err)
		}
		if err == nil {
			if err := files.verify(tmp); err != nil {
				t.Fatal(err)
			}
			name := filepath.Join(tmp, root, extra)
			if os.WriteFile(name, []byte("edit"), 0755) != nil || files.verify(tmp) == nil {
				t.Fatal("failed to detect equal-length change to staged file")
			}
			if os.WriteFile(name, []byte("file"), 0755) != nil || files.verify(tmp) != nil {
				t.Fatal("failed to verify restored file")
			}
			if os.WriteFile(name+".extra", []byte("file"), 0755) != nil || files.verify(tmp) == nil {
				t.Fatal("failed to detect unexpected staged file")
			}
			if os.Remove(name+".extra") != nil || os.Remove(name) != nil || files.verify(tmp) == nil {
				t.Fatal("failed to detect missing staged file")
			}
		}
	}
}
