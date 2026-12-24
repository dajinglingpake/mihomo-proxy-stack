package main

import (
	"bufio"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

type Config struct {
	RootDir          string
	ConfigDir        string
	UIDir            string
	ScriptsDir       string
	SubStoreDir      string
	SubStoreDataDir  string
	LogsDir          string
	MihomoBin        string
	NodeBin          string
	PythonBin        string
	ListenHost       string
	PanelPort        int
	SubStorePort     int
	SubStoreBackPort int
	SyncAPIPort      int
	ControllerHost   string
	ControllerPort   int
	ControllerSecret string
	MixedPort        int
	AllowLAN         bool
	BindAddress      string
	TZ               string
}

func parseEnvFile(path string) map[string]string {
	out := make(map[string]string)
	f, err := os.Open(path)
	if err != nil {
		return out
	}
	defer f.Close()

	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		if strings.HasPrefix(line, "export ") {
			line = strings.TrimSpace(strings.TrimPrefix(line, "export "))
		}
		key, val, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		key = strings.TrimSpace(key)
		val = strings.TrimSpace(val)
		if len(val) >= 2 && ((val[0] == '"' && val[len(val)-1] == '"') || (val[0] == '\'' && val[len(val)-1] == '\'')) {
			val = val[1 : len(val)-1]
		}
		if key != "" {
			out[key] = val
		}
	}
	return out
}

func getEnvInt(env map[string]string, key string, fallback int) int {
	raw := strings.TrimSpace(env[key])
	if raw == "" {
		return fallback
	}
	n, err := strconv.Atoi(raw)
	if err != nil || n < 1 || n > 65535 {
		return fallback
	}
	return n
}

func splitHostPort(addr string, defaultHost string, defaultPort int) (string, int) {
	addr = strings.TrimSpace(addr)
	if addr == "" {
		return defaultHost, defaultPort
	}
	idx := strings.LastIndex(addr, ":")
	if idx < 0 {
		return addr, defaultPort
	}
	host := strings.TrimSpace(addr[:idx])
	if host == "" {
		host = defaultHost
	}
	port, err := strconv.Atoi(strings.TrimSpace(addr[idx+1:]))
	if err != nil || port < 1 || port > 65535 {
		port = defaultPort
	}
	return host, port
}

func isLoopbackHost(host string) bool {
	h := strings.ToLower(strings.TrimSpace(host))
	return h == "" || h == "127.0.0.1" || h == "localhost" || h == "::1"
}

func loadConfig(rootDir string) *Config {
	absRoot, err := filepath.Abs(rootDir)
	if err != nil {
		absRoot = rootDir
	}
	configDir := filepath.Join(absRoot, "config")
	env := parseEnvFile(filepath.Join(configDir, "stack.env"))
	for k, v := range parseEnvFile(filepath.Join(configDir, "stack.local.env")) {
		env[k] = v
	}
	for _, entry := range os.Environ() {
		k, v, ok := strings.Cut(entry, "=")
		if !ok {
			continue
		}
		if _, exists := env[k]; exists || strings.HasPrefix(k, "MIHOMO_") || strings.HasPrefix(k, "CONTROLLER_") || strings.HasPrefix(k, "SUBSTORE_") || strings.HasPrefix(k, "SYNC_") || k == "LISTEN_HOST" || k == "PANEL_PORT" || k == "SUBSTORE_PORT" || k == "TZ" {
			env[k] = v
		}
	}

	listenHost := strings.TrimSpace(env["LISTEN_HOST"])
	if listenHost == "" {
		listenHost = "127.0.0.1"
	}
	loopback := isLoopbackHost(listenHost)

	panelPort := getEnvInt(env, "PANEL_PORT", 3001)
	subStorePort := getEnvInt(env, "SUBSTORE_PORT", 3002)
	subStoreBackPort := getEnvInt(env, "SUBSTORE_BACKEND_PORT", 3012)
	if subStoreBackPort == subStorePort {
		subStoreBackPort = subStorePort + 10
	}
	syncPort := getEnvInt(env, "SYNC_API_PORT", 3010)
	mixedPort := getEnvInt(env, "MIHOMO_MIXED_PORT", 7890)

	ctrlHostDefault := "127.0.0.1"
	if !loopback {
		ctrlHostDefault = "0.0.0.0"
	}
	ctrlHost, ctrlPort := splitHostPort(env["CONTROLLER_ADDR"], ctrlHostDefault, 19090)

	secret := strings.TrimSpace(env["CONTROLLER_SECRET"])
	if secret == "" {
		secret = "123456"
	}

	allowLAN := !loopback
	if raw := strings.ToLower(strings.TrimSpace(env["MIHOMO_ALLOW_LAN"])); raw != "" {
		allowLAN = raw == "true" || raw == "1" || raw == "yes"
	}
	bindAddr := strings.TrimSpace(env["MIHOMO_BIND_ADDRESS"])
	if bindAddr == "" {
		if allowLAN {
			bindAddr = "*"
		} else {
			bindAddr = "127.0.0.1"
		}
	}

	tz := strings.TrimSpace(env["TZ"])
	if tz == "" {
		tz = "Asia/Shanghai"
	}

	mihomoBin := filepath.Join(absRoot, "bin", "mihomo.exe")
	nodeBin := filepath.Join(absRoot, "bin", "node", "node.exe")
	pythonBin := filepath.Join(absRoot, "bin", "python", "python.exe")

	return &Config{
		RootDir:          absRoot,
		ConfigDir:        configDir,
		UIDir:            filepath.Join(absRoot, "ui"),
		ScriptsDir:       filepath.Join(absRoot, "scripts"),
		SubStoreDir:      filepath.Join(absRoot, "sub-store"),
		SubStoreDataDir:  filepath.Join(absRoot, "sub-store-data"),
		LogsDir:          filepath.Join(absRoot, "logs"),
		MihomoBin:        mihomoBin,
		NodeBin:          nodeBin,
		PythonBin:        pythonBin,
		ListenHost:       listenHost,
		PanelPort:        panelPort,
		SubStorePort:     subStorePort,
		SubStoreBackPort: subStoreBackPort,
		SyncAPIPort:      syncPort,
		ControllerHost:   ctrlHost,
		ControllerPort:   ctrlPort,
		ControllerSecret: secret,
		MixedPort:        mixedPort,
		AllowLAN:         allowLAN,
		BindAddress:      bindAddr,
		TZ:               tz,
	}
}

func (c *Config) PanelAddr() string {
	return fmt.Sprintf("%s:%d", c.ListenHost, c.PanelPort)
}

func (c *Config) PanelURL() string {
	host := c.ListenHost
	if host == "0.0.0.0" || host == "::" || host == "*" || host == "" {
		host = "127.0.0.1"
	}
	return fmt.Sprintf("http://%s:%d", host, c.PanelPort)
}

func (c *Config) GeneratedConfigPath() string {
	return filepath.Join(c.ConfigDir, "generated.yaml")
}

func (c *Config) BaseConfigPath() string {
	return filepath.Join(c.ConfigDir, "base.yaml")
}

func (c *Config) ensureDirectoriesAndConfig() error {
	for _, dir := range []string{c.ConfigDir, c.SubStoreDataDir, c.LogsDir} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return fmt.Errorf("create dir %s: %w", dir, err)
		}
	}
	genPath := c.GeneratedConfigPath()
	if _, err := os.Stat(genPath); os.IsNotExist(err) {
		base, err := os.ReadFile(c.BaseConfigPath())
		if err != nil {
			return fmt.Errorf("read base config %s: %w", c.BaseConfigPath(), err)
		}
		if err := os.WriteFile(genPath, base, 0o644); err != nil {
			return fmt.Errorf("write generated config %s: %w", genPath, err)
		}
	}
	return nil
}

func (c *Config) childBaseEnv() []string {
	env := os.Environ()
	allowLANStr := "false"
	if c.AllowLAN {
		allowLANStr = "true"
	}
	syncBind := "127.0.0.1"
	if !isLoopbackHost(c.ListenHost) {
		syncBind = "0.0.0.0"
	}
	subStoreInternal := fmt.Sprintf("http://127.0.0.1:%d", c.SubStorePort)
	subStoreBase := fmt.Sprintf("http://127.0.0.1:%d/substore", c.PanelPort)
	ctrlAddr := fmt.Sprintf("%s:%d", c.ControllerHost, c.ControllerPort)

	overrides := map[string]string{
		"TZ":                     c.TZ,
		"TIME_ZONE":              c.TZ,
		"MIHOMO_CONFIG_PATH":     c.GeneratedConfigPath(),
		"MIHOMO_PROXY_HOST":      "127.0.0.1",
		"MIHOMO_MIXED_PORT":      strconv.Itoa(c.MixedPort),
		"MIHOMO_ALLOW_LAN":       allowLANStr,
		"MIHOMO_BIND_ADDRESS":    c.BindAddress,
		"CONTROLLER_ADDR":        ctrlAddr,
		"CONTROLLER_SECRET":      c.ControllerSecret,
		"SYNC_BIND_HOST":         syncBind,
		"SYNC_API_PORT":          strconv.Itoa(c.SyncAPIPort),
		"SUBSTORE_INTERNAL_URL":  subStoreInternal,
		"SUBSTORE_BASE_URL":      subStoreBase,
		"PYTHONUTF8":             "1",
		"PYTHONIOENCODING":       "utf-8",
		"PYTHONUNBUFFERED":       "1",
	}

	merged := make(map[string]string, len(env)+len(overrides))
	for _, entry := range env {
		k, v, ok := strings.Cut(entry, "=")
		if ok {
			merged[k] = v
		}
	}
	for k, v := range overrides {
		merged[k] = v
	}

	out := make([]string, 0, len(merged))
	for k, v := range merged {
		out = append(out, k+"="+v)
	}
	return out
}
