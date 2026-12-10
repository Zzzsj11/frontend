package main

import (
	"bufio"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// env 环境变量为空时采用默认值。
func env(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

// number 解析整型配置并校验边界，避免错误配置带入运行循环。
func number(name string, fallback, low, high int) (int, error) {
	value, err := strconv.Atoi(env(name, strconv.Itoa(fallback)))
	if err != nil {
		return 0, fmt.Errorf("invalid %s", name)
	}
	return min(high, max(low, value)), nil
}

// loadSecrets 将运行时密钥装入环境，供数据库连接和 OSS SDK 使用。
func loadSecrets() error {
	file, err := os.Open(env("RUNTIME_SECRETS_FILE", "/run/secrets/runtime_secrets"))
	production := os.Getenv("APP_ENV") == "production"
	if errors.Is(err, os.ErrNotExist) && !production {
		return nil
	}
	if err != nil {
		return err
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil {
		return err
	}
	if production && info.Mode().Perm()&0077 != 0 {
		return errors.New("invalid runtime secret permissions")
	}
	lines := bufio.NewScanner(file)
	for lines.Scan() {
		line := strings.TrimSpace(lines.Text())
		key, value, ok := strings.Cut(line, "=")
		key = strings.TrimSpace(key)
		if !ok || strings.HasPrefix(line, "#") || key == "APP_ENV" || key == "DEPLOYMENT_TIER" || key == "TLS_DOMAIN" {
			continue
		}
		if err := os.Setenv(key, strings.Trim(strings.TrimSpace(value), "\"'")); err != nil {
			return err
		}
	}
	return lines.Err()
}

// databaseURL 把应用数据库配置转换为 Go PostgreSQL 驱动使用的 DSN。
func databaseURL() string {
	if dsn := os.Getenv("DATABASE_URL"); dsn != "" {
		return strings.Replace(dsn, "postgresql+asyncpg://", "postgresql://", 1)
	}
	return (&url.URL{Scheme: "postgresql", User: url.UserPassword(env("POSTGRES_USER", "mvagent"), env("POSTGRES_PASSWORD", "mvagent")),
		Host: net.JoinHostPort(env("POSTGRES_HOST", "127.0.0.1"), env("POSTGRES_PORT", "5433")),
		Path: "/" + env("POSTGRES_DB", "mvagent"), RawQuery: "sslmode=disable"}).String()
}

type config struct {
	slots, workers         int
	lease                  time.Duration
	limit                  int64
	prefix, region, bucket string
}

// readConfig 集中确定执行槽位、租约、大小上限和存储环境约束。
func readConfig() (config, error) {
	stale, err := number("WORKER_STALE_SECONDS", 180, 60, 86400)
	if err != nil {
		return config{}, err
	}
	limit, err := number("EXPORT_TEMP_LIMIT_MB", 16384, 1, 160000)
	if err != nil {
		return config{}, err
	}
	tier := env("DEPLOYMENT_TIER", "test")
	c := config{slots: 1, workers: 1, lease: time.Duration(stale) * time.Second, limit: int64(limit) << 20,
		prefix: strings.Trim(env("OSS_PREFIX", "mv/"+tier+"/media"), "/"), region: env("OSS_REGION", "cn-shenzhen"), bucket: os.Getenv("OSS_BUCKET")}
	if env("STORAGE_BACKEND", "oss") != "oss" || c.bucket == "" || os.Getenv("OSS_ACCESS_KEY_ID") == "" || os.Getenv("OSS_ACCESS_KEY_SECRET") == "" {
		return config{}, errors.New("Go export worker requires OSS storage and credentials")
	}
	if os.Getenv("APP_ENV") == "production" {
		domain := map[string]string{"test": "mv-test.epaipix.com", "production": "mv.epaipix.com"}[tier]
		validPrefix := regexp.MustCompile("^mv/" + regexp.QuoteMeta(tier) + "/media(/users/u-[a-f0-9]{32})?$")
		if os.Getenv("DEPLOYMENT_TIER") == "" || domain == "" || os.Getenv("TLS_DOMAIN") != domain || !validPrefix.MatchString(c.prefix) {
			return config{}, errors.New("OSS prefix or domain does not match deployment tier")
		}
	}
	return c, nil
}
