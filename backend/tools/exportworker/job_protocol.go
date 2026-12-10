package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strings"
	"time"

	"golang.org/x/time/rate"
)

// A scheduled Pod dials its own environment's MV listener. Kubernetes can start a
// replacement with the same Job name. Signed URLs never enter the Kubernetes API.
type jobConn struct {
	net.Conn
	reader *bufio.Reader
}

func socket(c net.Conn) *jobConn { return &jobConn{c, bufio.NewReader(c)} }
func (c *jobConn) message(v any) error {
	if err := c.SetWriteDeadline(time.Now().Add(2 * time.Minute)); err != nil {
		return err
	}
	return json.NewEncoder(c.Conn).Encode(v)
}
func (c *jobConn) receive(v any, maxBytes int64) error {
	if err := c.SetReadDeadline(time.Now().Add(2 * time.Minute)); err != nil {
		return err
	}
	var data []byte
	for {
		part, err := c.reader.ReadSlice('\n')
		if int64(len(data)+len(part)) > maxBytes {
			return errors.New("job frame exceeds limit")
		}
		data = append(data, part...)
		if err == nil {
			break
		}
		if !errors.Is(err, bufio.ErrBufferFull) {
			return err
		}
	}
	return json.Unmarshal(data, v)
}

type jobHello struct{ Job, Pod, Node string }
type jobWork struct {
	Operation string
	Manifest  packageRequest
}
type zipHeader struct{ Length int64 }
type jobAck struct{ Accepted bool }
type timedStream struct{ conn *jobConn }

func (s timedStream) Read(p []byte) (int, error) {
	if err := s.conn.SetReadDeadline(time.Now().Add(90 * time.Second)); err != nil {
		return 0, err
	}
	return s.conn.reader.Read(p)
}
func (s timedStream) Write(p []byte) (int, error) {
	if err := s.conn.SetWriteDeadline(time.Now().Add(90 * time.Second)); err != nil {
		return 0, err
	}
	return s.conn.Conn.Write(p)
}

func jobTLS(dir string, server bool) (*tls.Config, error) {
	ca, err := readPoolCA(dir + "/ca.crt")
	if err != nil {
		return nil, err
	}
	cert, err := tls.LoadX509KeyPair(dir+"/tls.crt", dir+"/tls.key")
	if err != nil {
		return nil, err
	}
	cfg := &tls.Config{MinVersion: tls.VersionTLS13, Certificates: []tls.Certificate{cert}}
	if server {
		cfg.ClientCAs = ca
		cfg.ClientAuth = tls.RequireAndVerifyClientCert
	} else {
		cfg.RootCAs = ca
		cfg.ServerName = "mv-job-receiver"
	}
	return cfg, nil
}

func runJobPod(ctx context.Context) error {
	// A partitioned kubelet can briefly keep a deleted Pod alive. Both generations
	// share the host network, so even in that window only one process can work.
	slot, err := net.Listen("tcp4", "127.0.0.1:19445")
	if err != nil {
		return errors.New("physical export slot is occupied")
	}
	defer slot.Close()
	const dir = "/job-identity"
	cfg, err := jobTLS(dir, false)
	if err != nil {
		return err
	}
	dialer := tls.Dialer{NetDialer: &net.Dialer{Timeout: 10 * time.Second}, Config: cfg}
	raw, err := dialer.DialContext(ctx, "tcp", os.Getenv("MV_JOB_RECEIVER"))
	if err != nil {
		return err
	}
	defer raw.Close()
	stop := context.AfterFunc(ctx, func() { _ = raw.Close() })
	defer stop()
	c := socket(raw)
	hello := jobHello{os.Getenv("MV_JOB_NAME"), os.Getenv("MV_POD_UID"), os.Getenv("MV_NODE_NAME")}
	if err = c.message(hello); err != nil {
		return err
	}
	var work jobWork
	if err = c.receive(&work, 20<<20); err != nil {
		return err
	}
	if work.Operation == "finished" {
		return nil
	}
	var access nodeAccess
	data, err := os.ReadFile(dir + "/access.json")
	if err != nil {
		return err
	}
	if err = json.Unmarshal(data, &access); err != nil {
		return err
	}
	p := work.Manifest
	if p.Limit <= 0 || p.Limit > 160000<<20 {
		return errors.New("invalid job limit")
	}
	n := nodeService{client: privateHTTP(), bandwidth: rate.NewLimiter(rate.Limit(32<<20), 256<<10)}
	switch work.Operation {
	case "package":
		for _, asset := range p.Assets {
			if !safeMember(asset.Name) || len(asset.Name) > 65535 {
				return errors.New("invalid job member")
			}
		}
		if int64(len(p.Parts)) != (p.Limit+partSize-1)/partSize || len(p.Parts) > maxMultipartParts {
			return errors.New("invalid part count")
		}
		for _, part := range p.Parts {
			if !access.permits(part) {
				return errors.New("invalid job destination")
			}
		}
		err = n.pack(ctx, access, p, func(event nodeEvent) error { return c.message(event) })
	case "fetch":
		if len(p.Assets) != 1 || !access.permits(p.Assets[0].URL) {
			return errors.New("invalid ZIP source")
		}
		var res *http.Response
		res, err = n.source(ctx, access, p.Assets[0].URL)
		if err != nil {
			return err
		}
		defer res.Body.Close()
		if res.ContentLength < 0 || res.ContentLength > p.Limit {
			return errors.New("invalid ZIP length")
		}
		if err = c.message(zipHeader{res.ContentLength}); err == nil {
			_, err = io.CopyN(timedStream{c}, res.Body, res.ContentLength)
		}
	default:
		return fmt.Errorf("unknown job operation")
	}
	if err != nil {
		return err
	}
	var ack jobAck
	if err = c.receive(&ack, 1024); err != nil {
		return err
	}
	if !ack.Accepted {
		return errors.New("transfer not acknowledged")
	}
	return nil
}

func jobClient(dir string) (*http.Client, error) {
	ca, err := readPoolCA(dir + "/api-ca.crt")
	if err != nil {
		return nil, err
	}
	cert, err := tls.LoadX509KeyPair(dir+"/api.crt", dir+"/api.key")
	if err != nil {
		return nil, err
	}
	c := privateHTTP()
	c.Transport.(*http.Transport).TLSClientConfig = &tls.Config{MinVersion: tls.VersionTLS12, RootCAs: ca, Certificates: []tls.Certificate{cert}}
	c.Timeout = 8 * time.Second
	return c, nil
}

func writeJobRequest(c *jobConn, operation string, p packageRequest) error {
	return c.message(jobWork{strings.TrimPrefix(operation, "/"), p})
}
