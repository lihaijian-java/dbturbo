package main

import (
	"net/http"
	"net/url"
	"os"
	"path"
	"strings"
)

// Only explicit HTTPS proxy settings are used. No auto-discovery, PAC script
// execution, credential prompts or fallback to unencrypted requests.
func proxyFor(spec, exceptions string) func(*http.Request) (*url.URL, error) {
	var address string
	for _, entry := range strings.FieldsFunc(spec, func(r rune) bool { return r == ';' || r == ' ' }) {
		name, value, ok := strings.Cut(entry, "=")
		if ok && strings.EqualFold(name, "https") {
			address = value
			break
		}
		if !ok && address == "" {
			address = name
		}
	}
	return func(r *http.Request) (*url.URL, error) {
		if os.Getenv("HTTPS_PROXY") != "" || os.Getenv("https_proxy") != "" {
			u, err := http.ProxyFromEnvironment(r)
			if err != nil || (u != nil && u.User != nil) {
				return nil, offline
			}
			return u, nil
		}
		if address == "" {
			return nil, nil
		}
		host := strings.ToLower(r.URL.Hostname())
		for _, skip := range strings.FieldsFunc(exceptions, func(r rune) bool { return r == ';' || r == ',' || r == ' ' }) {
			if match, _ := path.Match(strings.ToLower(skip), host); match {
				return nil, nil
			}
		}
		a := address
		if !strings.Contains(a, "://") {
			a = "http://" + a
		}
		u, err := url.Parse(a)
		if err != nil || u.Hostname() == "" || u.User != nil || (u.Scheme != "http" && u.Scheme != "https") ||
			u.RawQuery != "" || u.Fragment != "" || (u.Path != "" && u.Path != "/") {
			return nil, offline
		}
		return u, nil
	}
}
