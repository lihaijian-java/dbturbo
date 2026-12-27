package main

import (
	"context"
	"net"
	"os/exec"
	"strings"
	"time"
)

func systemProxy() (string, string) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	raw, err := exec.CommandContext(ctx, "/usr/sbin/scutil", "--proxy").Output()
	if err != nil {
		return "", ""
	}
	config := map[string]string{}
	skip := []string{}
	inExceptions := false
	for _, line := range strings.Split(string(raw), "\n") {
		line = strings.TrimSpace(line)
		if line == "}" {
			inExceptions = false
			continue
		}
		k, v, ok := strings.Cut(line, " : ")
		if !ok {
			continue
		}
		if k == "ExceptionsList" {
			inExceptions = true
			continue
		}
		if inExceptions {
			skip = append(skip, v)
			continue
		}
		config[k] = v
	}
	if config["HTTPSEnable"] != "1" || config["HTTPSProxy"] == "" || config["HTTPSPort"] == "" {
		return "", ""
	}
	return net.JoinHostPort(config["HTTPSProxy"], config["HTTPSPort"]), strings.Join(skip, ";")
}
