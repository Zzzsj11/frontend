package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/tls"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"sync"
	"text/template"
	"time"
)

//go:embed job.json
var jobTemplate string
var jobSpec = template.Must(template.New("job").Parse(jobTemplate))

type jobConfig struct {
	APIs            []string
	Receiver, Image string
	Slots           int
}
type jobRunner struct {
	cfg       jobConfig
	namespace string
	api       *http.Client
	listener  net.Listener
	mu        sync.Mutex
	pending   map[string]chan jobPeer
}
type jobPeer struct {
	conn  *jobConn
	hello jobHello
}

func loadJobRunner(dir, tier string) (*jobRunner, error) {
	data, err := os.ReadFile(dir + "/jobs.json")
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var cfg jobConfig
	if err = json.Unmarshal(data, &cfg); err != nil {
		return nil, err
	}
	if tier != "test" && tier != "production" {
		return nil, errors.New("invalid job tier")
	}
	host, port, err := net.SplitHostPort(cfg.Receiver)
	if err != nil || net.ParseIP(host) == nil || !net.ParseIP(host).IsPrivate() || port != "9445" || cfg.Slots < 1 || cfg.Slots > 4 || len(cfg.APIs) < 1 || len(cfg.APIs) > 3 || !regexp.MustCompile(`^[a-z0-9./_-]+:git-[a-f0-9]{40}$`).MatchString(cfg.Image) {
		return nil, errors.New("invalid Kubernetes Job configuration")
	}
	for _, endpoint := range cfg.APIs {
		u, e := url.Parse(endpoint)
		if e != nil || u.Scheme != "https" || u.Port() != "6443" || u.RequestURI() != "/" || u.User != nil || !net.ParseIP(u.Hostname()).IsPrivate() {
			return nil, errors.New("invalid Kubernetes API endpoint")
		}
	}
	api, err := jobClient(dir)
	if err != nil {
		return nil, err
	}
	identity, err := jobTLS(dir, true)
	if err != nil {
		return nil, err
	}
	listener, err := tls.Listen("tcp", ":9445", identity)
	if err != nil {
		return nil, err
	}
	j := &jobRunner{cfg: cfg, api: api, listener: listener, namespace: "mv-export-" + tier, pending: map[string]chan jobPeer{}}
	go j.accept()
	return j, nil
}
func (j *jobRunner) accept() {
	for {
		conn, err := j.listener.Accept()
		if err != nil {
			return
		}
		go func() {
			c := socket(conn)
			var hello jobHello
			if err := c.receive(&hello, 1024); err != nil {
				conn.Close()
				return
			}
			j.mu.Lock()
			peers := j.pending[hello.Job]
			j.mu.Unlock()
			if peers == nil {
				_ = c.message(jobWork{Operation: "finished"})
				conn.Close()
				return
			}
			select {
			case peers <- jobPeer{c, hello}:
			case <-time.After(5 * time.Second):
				conn.Close()
			}
		}()
	}
}
func (j *jobRunner) resource(ctx context.Context, method, name string, payload []byte) (int, []byte, error) {
	path := "/apis/batch/v1/namespaces/" + j.namespace + "/jobs" + name
	for _, endpoint := range j.cfg.APIs {
		req, err := http.NewRequestWithContext(ctx, method, endpoint+path, bytes.NewReader(payload))
		if err != nil {
			return 0, nil, err
		}
		req.Header.Set("Content-Type", "application/json")
		res, err := j.api.Do(req)
		if err != nil {
			if ctx.Err() != nil {
				return 0, nil, ctx.Err()
			}
			continue
		}
		data, err := io.ReadAll(io.LimitReader(res.Body, 2<<20))
		res.Body.Close()
		if err != nil || res.StatusCode >= 500 || res.StatusCode == 429 {
			continue
		}
		return res.StatusCode, data, nil
	}
	return 0, nil, errors.New("Kubernetes API temporarily unavailable")
}

type transferAttempt func(context.Context, *jobConn) error

// A transfer error closes the stream. The Pod exits nonzero and the Job controller
// owns the retry. The receiver only accepts connections from Pods that K8s starts.
func (j *jobRunner) execute(ctx context.Context, operation string, attempt transferAttempt) error {
	ctx, stop := context.WithTimeout(ctx, 5*time.Hour)
	defer stop()
	var id [16]byte
	if _, err := rand.Read(id[:]); err != nil {
		return err
	}
	name := "mv-" + operation + "-" + hex.EncodeToString(id[:])
	var payload bytes.Buffer
	if err := jobSpec.Execute(&payload, struct{ Name, Operation, Image, Receiver string }{name, operation, j.cfg.Image, j.cfg.Receiver}); err != nil {
		return err
	}
	peers := make(chan jobPeer)
	j.mu.Lock()
	j.pending[name] = peers
	j.mu.Unlock()
	defer func() { j.mu.Lock(); delete(j.pending, name); j.mu.Unlock() }()
	submitted := false
	defer func() {
		if ctx.Err() != nil && submitted {
			cleanup, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			defer cancel()
			_, _, _ = j.resource(cleanup, "DELETE", "/"+name, []byte(`{"propagationPolicy":"Background"}`))
		}
	}()
	ticker := time.NewTicker(3 * time.Second)
	defer ticker.Stop()
	for {
		if !submitted {
			code, _, err := j.resource(ctx, "POST", "", payload.Bytes())
			if err == nil {
				if code != 201 && code != 409 {
					return fmt.Errorf("Kubernetes Job submission returned %d", code)
				}
				submitted = true
				log.Printf("Kubernetes Job %s submitted", name)
			}
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case peer := <-peers:
			log.Printf("Kubernetes Job %s pod %s on %s started", name, peer.hello.Pod, peer.hello.Node)
			release := context.AfterFunc(ctx, func() { peer.conn.Close() })
			err := attempt(ctx, peer.conn)
			if err == nil {
				_ = peer.conn.message(jobAck{true})
			}
			release()
			peer.conn.Close()
			if err == nil {
				log.Printf("Kubernetes Job %s received", name)
				return nil
			}
			if ctx.Err() != nil {
				return ctx.Err()
			}
			log.Printf("Kubernetes Job %s transfer interrupted (%T)", name, err)
			var permanent *jobLocalError
			if errors.As(err, &permanent) {
				stop()
				return err
			}
		case <-ticker.C:
			if !submitted {
				continue
			}
			code, data, err := j.resource(ctx, "GET", "/"+name, nil)
			if err != nil {
				continue
			}
			if code != 200 {
				return fmt.Errorf("Kubernetes Job lookup returned %d", code)
			}
			var obj struct {
				Status struct {
					Conditions []struct{ Type, Status string }
				}
			}
			if err = json.Unmarshal(data, &obj); err != nil {
				return err
			}
			for _, cond := range obj.Status.Conditions {
				if cond.Status == "True" && (cond.Type == "Failed" || cond.Type == "Complete") {
					return fmt.Errorf("Job %s ended before transfer confirmation", name)
				}
			}
		}
	}
}

type jobLocalError struct{ error }

func localJobError(err error) error {
	if err == nil {
		return nil
	}
	return &jobLocalError{err}
}

func (j *jobRunner) close() { j.listener.Close(); j.api.CloseIdleConnections() }
func poolCapacity(s storage) int {
	if s.jobs != nil {
		return s.jobs.cfg.Slots
	}
	if s.pool != nil {
		return len(s.pool.endpoints)
	}
	return 0
}
func jobDir() string {
	return strings.TrimRight(env("EXPORT_NODE_TLS_DIR", "/run/export-pool"), "/") + "/jobs"
}
