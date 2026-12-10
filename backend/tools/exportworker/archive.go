package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path"
	"strings"
	"sync"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
)

const partSize = 16 << 20
const fixedPartBuffers = 8
const sourceLimit = 500 << 20

type storage struct {
	bundleIO               *bundleIO
	jobs                   *jobRunner
	pool                   *nodePool
	bucket                 *oss.Bucket
	client, public         *http.Client
	host, internal, prefix string
}

// newStorage 为同环境 OSS 和外部媒体准备各自的连接逻辑，内网 OSS 使用配置的凭据签名。
func newStorage(c config) (storage, error) {
	suffix := ".oss-" + c.region
	host := c.bucket + suffix + ".aliyuncs.com"
	internal := c.bucket + suffix + "-internal.aliyuncs.com"
	sdk, err := oss.New("https://oss-"+c.region+"-internal.aliyuncs.com", os.Getenv("OSS_ACCESS_KEY_ID"), os.Getenv("OSS_ACCESS_KEY_SECRET"),
		oss.AuthVersion(oss.AuthV4), oss.Region(c.region), oss.Timeout(8, 180))
	if err != nil {
		return storage{}, err
	}
	bucket, err := sdk.Bucket(c.bucket)
	if err != nil {
		return storage{}, err
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.Proxy = nil
	transport.MaxIdleConnsPerHost = 32
	rejectRedirect := func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	restricted := transport.Clone()
	restricted.DialContext = publicDial
	return storage{bucket: bucket, client: &http.Client{Transport: transport, Timeout: 180 * time.Second, CheckRedirect: rejectRedirect},
		public: &http.Client{Transport: restricted, Timeout: 180 * time.Second, CheckRedirect: rejectRedirect}, host: host, internal: internal, prefix: c.prefix}, nil
}

var providerProxyRange = netip.MustParsePrefix("198.18.0.0/15")

var reserved = []netip.Prefix{
	netip.MustParsePrefix("100.64.0.0/10"), netip.MustParsePrefix("192.0.0.0/24"), providerProxyRange,
	netip.MustParsePrefix("240.0.0.0/4"), netip.MustParsePrefix("64:ff9b::/96"), netip.MustParsePrefix("64:ff9b:1::/48"),
	netip.MustParsePrefix("2002::/16"), netip.MustParsePrefix("2001::/32"),
}

// publicDial 解析历史媒体的目标地址并筛掉非公网地址，连接时使用已校验的 IP。
func publicDial(ctx context.Context, network, addr string) (net.Conn, error) {
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return nil, err
	}
	ips, err := net.DefaultResolver.LookupNetIP(ctx, "ip", host)
	if err != nil {
		return nil, err
	}
	dialer := net.Dialer{Timeout: 8 * time.Second}
	var checked []netip.Addr
	for _, address := range ips {
		ip := address.Unmap()
		if host == "files.toapis.cn" && port == "443" && providerProxyRange.Contains(ip) {
			checked = append(checked, ip)
			continue
		}
		if !ip.IsGlobalUnicast() || ip.IsPrivate() {
			return nil, errors.New("media host resolved to a private address")
		}
		for _, subnet := range reserved {
			if subnet.Contains(ip) {
				return nil, errors.New("media host resolved to a reserved address")
			}
		}
		checked = append(checked, ip)
	}
	for _, ip := range checked {
		conn, err := dialer.DialContext(ctx, network, net.JoinHostPort(ip.String(), port))
		if err == nil {
			return conn, nil
		}
	}
	return nil, errors.New("media host has no reachable public address")
}

// get 逐跳读取媒体重定向，每次重新执行 URL 和连接检查。
func (s storage) get(ctx context.Context, raw string) (*http.Response, error) {
	for range 4 {
		response, err := s.getOnce(ctx, raw)
		if err != nil {
			return nil, err
		}
		if response.StatusCode == http.StatusOK {
			return response, nil
		}
		response.Body.Close()
		if response.StatusCode < 300 || response.StatusCode >= 400 || response.Header.Get("Location") == "" {
			return nil, fmt.Errorf("media GET returned HTTP %d", response.StatusCode)
		}
		original, _ := url.Parse(raw)
		target, err := original.Parse(response.Header.Get("Location"))
		if err != nil {
			return nil, errors.New("invalid media redirect")
		}
		raw = target.String()
	}
	return nil, errors.New("too many media redirects")
}

// getOnce 校验来源 URL。同桶对象必须位于当前环境前缀内，再切换到 OSS 内网地址。
func (s storage) getOnce(ctx context.Context, raw string) (*http.Response, error) {
	u, err := url.Parse(raw)
	if err != nil || u.User != nil || u.Hostname() == "" {
		return nil, errors.New("invalid media URL")
	}
	https := u.Scheme == "https" && (u.Port() == "" || u.Port() == "443")
	legacyHTTP := u.Scheme == "http" && u.Hostname() == "store.vod-qcloud.com" && (u.Port() == "" || u.Port() == "80")
	if !https && !legacyHTTP {
		return nil, errors.New("invalid media URL scheme or port")
	}
	client := s.public
	if strings.EqualFold(u.Hostname(), s.host) {
		clean := strings.TrimPrefix(u.Path, "/")
		if u.Host != s.host || !strings.HasPrefix(clean, s.prefix+"/") || path.Clean(clean) != clean || strings.ContainsAny(clean, "%\\") || u.RawQuery != "" || u.Fragment != "" {
			return nil, errors.New("invalid OSS object path")
		}
		u.Host = s.internal
		client = s.client
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, errors.New("invalid media request")
	}
	req.Header.Set("Accept-Encoding", "identity")
	response, err := client.Do(req)
	if err != nil {
		return nil, errors.New("media GET failed")
	}
	return response, nil
}

type multipart struct {
	uploadStart  sync.Once
	bundleIO     *bundleIO
	ctx          context.Context
	cancel       context.CancelCauseFunc
	bucket       *oss.Bucket
	upload       oss.InitiateMultipartUploadResult
	pending      []byte
	parts        []*oss.UploadPart
	slots        chan struct{}
	buffers      chan []byte
	wg           sync.WaitGroup
	total, limit int64
	progress     *transferProgress
}

const maxMultipartParts = 10000
const minMultipartPart = 100 << 10

// submit 把当前缓冲的字节交给异步上传，上传结束后归还缓冲。
func (m *multipart) submit() error {
	if len(m.pending) == 0 {
		return nil
	}
	body := m.pending
	m.pending = nil
	return m.submitReader(bytes.NewReader(body), int64(len(body)), func() {
		m.buffers <- body[:0]
	})
}

// submitReader 先固定分片编号，再启动上传协程。上传可乱序完成，最终按编号组装。
func (m *multipart) submitReader(body io.Reader, size int64, release func()) error {
	if len(m.parts) >= maxMultipartParts {
		release()
		return errors.New("too many OSS parts")
	}
	select {
	case m.slots <- struct{}{}:
	case <-m.ctx.Done():
		release()
		return context.Cause(m.ctx)
	}
	// 分片编号在启动协程前分配；协程只写回自己的上传结果。
	number := len(m.parts) + 1
	part := new(oss.UploadPart)
	m.parts = append(m.parts, part)
	m.wg.Add(1)
	go func() {
		defer m.wg.Done()
		defer func() { release(); <-m.slots }()
		if m.bundleIO != nil {
			m.uploadStart.Do(func() { log.Print("bundle OSS upload started") })
			body = limitedReader(m.ctx, body, m.bundleIO.upload)
		}
		uploaded, err := m.bucket.UploadPart(m.upload, body, size, number, oss.WithContext(m.ctx))
		if err != nil || uploaded.ETag == "" {
			m.cancel(fmt.Errorf("OSS part %d failed", number))
			return
		}
		*part = uploaded
		m.progress.uploaded.Add(size)
		m.progress.signal()
	}()
	return nil
}

// Write 实现 io.Writer，让 ZIP 写入端可以把数据作为字节流交给分片缓冲。
func (m *multipart) Write(data []byte) (int, error) {
	if m.total+int64(len(data)) > m.limit {
		return 0, errors.New("archive exceeds size limit")
	}
	written := 0
	for len(data) > 0 {
		if err := context.Cause(m.ctx); err != nil {
			return written, err
		}
		if m.pending == nil {
			select {
			case m.pending = <-m.buffers:
			case <-m.ctx.Done():
				return written, context.Cause(m.ctx)
			}
			if m.pending == nil {
				m.pending = make([]byte, 0, partSize)
			}
		}
		n := min(len(data), partSize-len(m.pending))
		m.pending = append(m.pending, data[:n]...)
		data = data[n:]
		written += n
		m.total += int64(n)
		if len(m.pending) == partSize {
			if err := m.submit(); err != nil {
				return written, err
			}
		}
	}
	return written, nil
}

type sourceSize func(source, int64) error

// safeMember 约束归档内路径，避免绝对路径和目录穿越。
func safeMember(name string) bool {
	return name != "" && name != "." && name != ".." && name == path.Clean(name) && !strings.HasPrefix(name, "/") &&
		!strings.HasPrefix(name, "../") && !strings.ContainsAny(name, "\\:\x00")
}
