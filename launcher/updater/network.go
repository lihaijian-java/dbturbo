package main

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const repo = "lihaijian-java/dbturbo"
const releases = "https://api.github.com/repos/" + repo + "/releases/latest"
const releasesPage = "https://github.com/" + repo + "/releases/"
const latestLink = releasesPage + "latest"
const tagLink = releasesPage + "tag/v"
const downloads = releasesPage + "download/v"

var (
	badRelease = errors.New("release")
	offline    = errors.New("network")
	throttled  = errors.New("limit")
	noRelease  = errors.New("missing")
	access     = errors.New("storage")
)

type assetInfo struct {
	Name    string `json:"name"`
	Digest  string `json:"digest"`
	Size    int64  `json:"size"`
	State   string `json:"state"`
	Address string `json:"browser_download_url"`
}
type releaseInfo struct {
	Tag        string      `json:"tag_name"`
	Draft      *bool       `json:"draft"`
	Prerelease *bool       `json:"prerelease"`
	Assets     []assetInfo `json:"assets"`
}
type release struct {
	Version   string
	Statement []byte
	Package   asset
}

type fetcher func(context.Context, string) (io.ReadCloser, error)

func trustedURL(u *url.URL) bool {
	if u == nil || u.Scheme != "https" || u.User != nil || u.Fragment != "" || u.Opaque != "" {
		return false
	}
	switch u.Host {
	case "api.github.com", "github.com", "release-assets.githubusercontent.com",
		"objects.githubusercontent.com", "github-releases.githubusercontent.com":
		return true
	}
	return false
}

func github() fetcher {
	client := &http.Client{
		Transport: &http.Transport{
			Proxy:                  proxyFor(systemProxy()),
			DialContext:            (&net.Dialer{Timeout: 12 * time.Second}).DialContext,
			TLSClientConfig:        &tls.Config{MinVersion: tls.VersionTLS12},
			TLSHandshakeTimeout:    12 * time.Second,
			ResponseHeaderTimeout:  25 * time.Second,
			IdleConnTimeout:        25 * time.Second,
			MaxResponseHeaderBytes: 128 << 10,
			DisableCompression:     true,
		},
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 5 || !trustedURL(req.URL) {
				return badRelease
			}
			if via[0].URL.String() == latestLink {
				return http.ErrUseLastResponse
			}
			req.Header.Del("Referer")
			return nil
		},
	}
	return func(ctx context.Context, endpoint string) (io.ReadCloser, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
		if err != nil || !trustedURL(req.URL) {
			return nil, badRelease
		}
		req.Header.Set("User-Agent", "DBTurbo-Update")
		if endpoint == releases {
			req.Header.Set("Accept", "application/vnd.github+json")
		}
		response, err := client.Do(req)
		if err != nil {
			if errors.Is(err, badRelease) {
				return nil, badRelease
			}
			return nil, offline
		}
		if endpoint == latestLink && (response.StatusCode == 302 || response.StatusCode == 307) {
			response.Body.Close()
			redirect, err := response.Location()
			if err != nil || !strings.HasPrefix(redirect.String(), tagLink) {
				return nil, badRelease
			}
			return io.NopCloser(strings.NewReader(strings.TrimPrefix(redirect.String(), tagLink))), nil
		}
		if response.StatusCode != http.StatusOK {
			response.Body.Close()
			switch response.StatusCode {
			case 403, 429:
				return nil, throttled
			case 404:
				return nil, noRelease
			default:
				return nil, offline
			}
		}
		return response.Body, nil
	}
}

func bytesFrom(ctx context.Context, get fetcher, endpoint string, limit int64) ([]byte, error) {
	source, err := get(ctx, endpoint)
	if err != nil {
		return nil, err
	}
	defer source.Close()
	raw, err := io.ReadAll(io.LimitReader(source, limit+1))
	if err != nil {
		return nil, offline
	}
	if int64(len(raw)) > limit {
		return nil, badRelease
	}
	return raw, nil
}

func hashBytes(raw []byte) string {
	h := sha256.Sum256(raw)
	return hex.EncodeToString(h[:])
}

func latest(ctx context.Context, get fetcher, installed, native, key string) (release, error) {
	var result release
	ctx, cancel := context.WithTimeout(ctx, 48*time.Second)
	defer cancel()
	data, err := bytesFrom(ctx, get, releases, 2<<20)
	if err == throttled || err == offline {
		// Anonymous API quota may be shared across a network. The release
		// redirect supplies a version hint ONLY. Never trust package data
		// until the same embedded key verifies the complete signed statement.
		tag, linkErr := bytesFrom(ctx, get, latestLink, 24)
		if linkErr != nil {
			return result, err
		}
		return withSignedTag(ctx, get, string(tag), installed, native, key)
	}
	if err != nil {
		return result, err
	}
	var r releaseInfo
	if json.Unmarshal(data, &r) != nil || r.Draft == nil || r.Prerelease == nil || *r.Draft || *r.Prerelease ||
		!strings.HasPrefix(r.Tag, "v") || len(r.Assets) > 256 {
		return result, badRelease
	}
	target := strings.TrimPrefix(r.Tag, "v")
	higher, err := newer(target, installed)
	if err != nil {
		return result, err
	}
	result.Version = target
	if !higher {
		return result, nil
	}

	indexed := make(map[string]assetInfo)
	for _, file := range r.Assets {
		if _, present := indexed[file.Name]; present {
			return result, badRelease
		}
		indexed[file.Name] = file
	}
	address := downloads + target + "/"
	valid := func(a assetInfo, size int64, hash string) bool {
		return a.State == "uploaded" && a.Size == size && a.Address == address+a.Name && a.Digest == "sha256:"+hash
	}
	meta, ok := indexed[manifestFile]
	if !ok || meta.Size <= 0 || meta.Size > 4096 || meta.Address != address+manifestFile {
		return result, badManifest
	}
	raw, err := bytesFrom(ctx, get, address+manifestFile, 4096)
	if err != nil {
		return result, err
	}
	if !valid(meta, int64(len(raw)), hashBytes(raw)) {
		return result, badManifest
	}
	items, err := verifyManifest(raw, target, key)
	if err != nil {
		return result, err
	}
	for name, item := range items {
		if !valid(indexed[name], item.Size, item.SHA) {
			return result, badPackage
		}
	}
	result.Statement = raw
	result.Package, ok = items[native]
	if !ok {
		return result, badPackage
	}
	return result, nil
}

func withSignedTag(ctx context.Context, get fetcher, target, installed, native, key string) (release, error) {
	result := release{Version: target}
	higher, err := newer(target, installed)
	if err != nil || !higher {
		return result, err
	}
	raw, err := bytesFrom(ctx, get, downloads+target+"/"+manifestFile, 4096)
	if err == noRelease {
		return result, badManifest
	}
	if err != nil {
		return result, err
	}
	items, err := verifyManifest(raw, target, key)
	if err != nil {
		return result, err
	}
	item, ok := items[native]
	if !ok {
		return result, badPackage
	}
	result.Package = item
	result.Statement = raw
	return result, nil
}
