// The release statement is a short, signed, canonical ASCII document.
// The trust anchor is distributed in the launcher package, never fetched.
package main

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/sha256"
	"crypto/x509"
	_ "embed"
	"encoding/base64"
	"errors"
	"regexp"
	"runtime"
	"strconv"
	"strings"
)

//go:embed release.pub
var publicKey string

// Set from VERSION by the build.
var version string

var packageNames = []string{"DBTurbo-windows-x64.exe", "DBTurbo-macos-arm64.zip", "DBTurbo-macos-x64.zip"}

const manifestFile = "DBTurbo-update-v1.txt"
const maxSize = 1 << 30

var (
	badManifest = errors.New("signature")
	badPackage  = errors.New("package")
	badVersion  = errors.New("version")
	digestRE    = regexp.MustCompile("^[a-f0-9]{64}$")
)

type asset struct {
	Name string
	Size int64
	SHA  string
}

func nativePackage() string {
	switch runtime.GOOS + "/" + runtime.GOARCH {
	case "windows/amd64":
		return packageNames[0]
	case "darwin/arm64":
		return packageNames[1]
	case "darwin/amd64":
		return packageNames[2]
	}
	return ""
}

func parseVersion(s string) ([3]int, bool) {
	var v [3]int
	parts := strings.Split(s, ".")
	if len(parts) != len(v) {
		return v, false
	}
	for i, p := range parts {
		n, err := strconv.ParseUint(p, 10, 16)
		if err != nil || strconv.FormatUint(n, 10) != p {
			return v, false
		}
		v[i] = int(n)
	}
	return v, true
}

func newer(target, installed string) (bool, error) {
	a, ok := parseVersion(target)
	b, valid := parseVersion(installed)
	if !ok || !valid {
		return false, badVersion
	}
	for i := range a {
		if a[i] != b[i] {
			return a[i] > b[i], nil
		}
	}
	return false, nil
}

func verifyManifest(raw []byte, target, anchor string) (map[string]asset, error) {
	if _, ok := parseVersion(target); !ok || len(raw) > 4096 {
		return nil, badManifest
	}
	parts := strings.Split(string(raw), "\n")
	if len(parts) != 7 || parts[0] != "dbturbo/release/v1" || parts[1] != "version "+target ||
		parts[6] != "" || !strings.HasPrefix(parts[5], "signature ") {
		return nil, badManifest
	}
	der, err := base64.StdEncoding.Strict().DecodeString(strings.TrimSpace(anchor))
	if err != nil {
		return nil, badManifest
	}
	key, err := x509.ParsePKIXPublicKey(der)
	pk, ok := key.(*ecdsa.PublicKey)
	if err != nil || !ok || pk.Curve != elliptic.P256() {
		return nil, badManifest
	}
	encoded := strings.TrimPrefix(parts[5], "signature ")
	signature, err := base64.StdEncoding.Strict().DecodeString(encoded)
	h := sha256.Sum256([]byte(strings.Join(parts[:5], "\n") + "\n"))
	if err != nil || base64.StdEncoding.EncodeToString(signature) != encoded ||
		!ecdsa.VerifyASN1(pk, h[:], signature) {
		return nil, badManifest
	}
	assets := make(map[string]asset)
	for i, name := range packageNames {
		row := strings.Split(parts[2+i], " ")
		if len(row) != 3 || !digestRE.MatchString(row[0]) || row[2] != name {
			return nil, badManifest
		}
		size, err := strconv.ParseInt(row[1], 10, 64)
		if err != nil || size < 1<<20 || size > maxSize || strconv.FormatInt(size, 10) != row[1] {
			return nil, badManifest
		}
		assets[name] = asset{name, size, row[0]}
	}
	return assets, nil
}
