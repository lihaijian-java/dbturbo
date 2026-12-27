//go:build !darwin && !windows

package main

import "context"

// Permit portable tests of signature, archive and network code. There is no
// update target or application installer for these operating systems.
type pending struct{}

func (*pending) cleanup()                                              {}
func (*pending) replace() error                                        { return notInstalled }
func prepare(context.Context, string, asset, string) (*pending, error) { return nil, notInstalled }
func notifyFailure()                                                   {}
func systemProxy() (string, string)                                    { return "", "" }
