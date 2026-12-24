package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func buildFakeSFX(t *testing.T, files map[string]string) (string, string) {
	t.Helper()
	var payload bytes.Buffer
	zw := zip.NewWriter(&payload)
	for name, content := range files {
		w, err := zw.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write([]byte(content)); err != nil {
			t.Fatal(err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}

	stub := []byte("FAKE_PE_STUB_HEADER_DATA")
	payloadBytes := payload.Bytes()
	sum := sha256.Sum256(payloadBytes)

	trailer := make([]byte, bundleTrailerSize)
	copy(trailer[0:8], bundleMagic)
	binary.LittleEndian.PutUint64(trailer[8:16], uint64(len(stub)))
	binary.LittleEndian.PutUint64(trailer[16:24], uint64(len(payloadBytes)))
	copy(trailer[24:56], sum[:])
	binary.LittleEndian.PutUint64(trailer[56:64], bundleFormatVersion)

	outPath := filepath.Join(t.TempDir(), "MihomoStack.exe")
	var full bytes.Buffer
	full.Write(stub)
	full.Write(payloadBytes)
	full.Write(trailer)
	if err := os.WriteFile(outPath, full.Bytes(), 0o755); err != nil {
		t.Fatal(err)
	}
	return outPath, hex.EncodeToString(sum[:])
}

func basePayload(version string) map[string]string {
	return map[string]string{
		"bin/mihomo.exe":                "mihomo-" + version,
		"bin/node/node.exe":             "node-" + version,
		"bin/python/python.exe":         "python-" + version,
		"scripts/auto_sync.py":          "sync-" + version,
		"ui/index.html":                 "<html>ui-" + version + "</html>",
		"sub-store/sub-store.bundle.js": "substore-" + version,
		"config/base.yaml":              "mixed-port: 7890 # " + version,
		"config/direct-rules.list":      "DOMAIN-SUFFIX,example.com\n",
		"config/stack.env":              "LISTEN_HOST=\"127.0.0.1\" # " + version,
		"config/Country.mmdb":           "mmdb-" + version,
		"使用说明.txt":                      "doc-" + version,
	}
}

func TestSingleFileExtractReuseAndSafeUpgrade(t *testing.T) {
	dataDir := t.TempDir()

	// 1. First run extracts everything and writes stamp.
	v1Files := basePayload("v1")
	v1Files["ui/_nuxt/old-chunk.js"] = "stale-v1"
	v1Exe, v1Sha := buildFakeSFX(t, v1Files)

	info1, f1, err := readBundleInfo(v1Exe)
	if err != nil || info1 == nil {
		t.Fatalf("readBundleInfo v1 failed: info=%v err=%v", info1, err)
	}
	defer f1.Close()
	if info1.SHA256 != v1Sha {
		t.Fatalf("sha mismatch: got %s want %s", info1.SHA256, v1Sha)
	}

	extracted, err := ensureBundleExtracted(info1, f1, dataDir, nil)
	if err != nil || !extracted {
		t.Fatalf("expected initial extraction, got extracted=%v err=%v", extracted, err)
	}

	// Simulate user customizations, subscriptions, generated config, newer Geo file, and logs.
	userFiles := map[string]string{
		"config/stack.local.env":                  "LISTEN_HOST=\"0.0.0.0\"\n",
		"config/proxy-group-overrides.local.json": `{"groups":["mine"]}`,
		"config/generated.yaml":                   "user-generated-config",
		"config/cache.db":                         "user-cache-db",
		"config/Country.mmdb":                     "user-newer-mmdb",
		"sub-store-data/sub-store.json":           `{"subs":[{"name":"boss"}]}`,
		"sub-store-data/root.json":                `{"custom":true}`,
		"logs/launcher.log":                       "keep-my-log",
	}
	for rel, content := range userFiles {
		full := filepath.Join(dataDir, filepath.FromSlash(rel))
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}

	// 2. Second launch with identical exe skips re-extraction.
	extracted, err = ensureBundleExtracted(info1, f1, dataDir, nil)
	if err != nil || extracted {
		t.Fatalf("expected reuse without extract, got extracted=%v err=%v", extracted, err)
	}

	// 3. Upgrade to v2 (even if v2 payload tries to overwrite protected user paths!).
	v2Files := basePayload("v2")
	v2Files["ui/_nuxt/new-chunk.js"] = "fresh-v2"
	v2Files["config/stack.local.env"] = "EVIL_OVERWRITE"
	v2Files["config/generated.yaml"] = "EVIL_OVERWRITE"
	v2Files["sub-store-data/sub-store.json"] = "EVIL_OVERWRITE"
	v2Files["logs/launcher.log"] = "EVIL_OVERWRITE"
	v2Exe, v2Sha := buildFakeSFX(t, v2Files)

	info2, f2, err := readBundleInfo(v2Exe)
	if err != nil || info2 == nil {
		t.Fatalf("readBundleInfo v2 failed: info=%v err=%v", info2, err)
	}
	defer f2.Close()
	if info2.SHA256 == v1Sha || info2.SHA256 != v2Sha {
		t.Fatalf("unexpected v2 sha: %s", info2.SHA256)
	}

	extracted, err = ensureBundleExtracted(info2, f2, dataDir, nil)
	if err != nil || !extracted {
		t.Fatalf("expected upgrade extraction, got extracted=%v err=%v", extracted, err)
	}

	// Runtime and default templates updated; stale ui chunk removed.
	for rel, want := range map[string]string{
		"bin/mihomo.exe":        "mihomo-v2",
		"scripts/auto_sync.py":  "sync-v2",
		"ui/index.html":         "<html>ui-v2</html>",
		"ui/_nuxt/new-chunk.js": "fresh-v2",
		"config/base.yaml":      "mixed-port: 7890 # v2",
		"config/stack.env":      "LISTEN_HOST=\"127.0.0.1\" # v2",
	} {
		got, err := os.ReadFile(filepath.Join(dataDir, filepath.FromSlash(rel)))
		if err != nil || string(got) != want {
			t.Fatalf("%s: got %q (err=%v), want %q", rel, string(got), err, want)
		}
	}
	if _, err := os.Stat(filepath.Join(dataDir, "ui", "_nuxt", "old-chunk.js")); !os.IsNotExist(err) {
		t.Fatalf("expected stale ui/_nuxt/old-chunk.js to be removed after upgrade")
	}

	// All protected user files and existing Geo data strictly preserved.
	for rel, want := range userFiles {
		got, err := os.ReadFile(filepath.Join(dataDir, filepath.FromSlash(rel)))
		if err != nil || string(got) != want {
			t.Fatalf("protected file %s was clobbered: got %q (err=%v), want %q", rel, string(got), err, want)
		}
	}
}

func TestReadBundleInfoRejectsCorruptTrailer(t *testing.T) {
	// Plain file without magic returns nil, nil
	plain := filepath.Join(t.TempDir(), "plain.exe")
	if err := os.WriteFile(plain, bytes.Repeat([]byte("A"), 128), 0o644); err != nil {
		t.Fatal(err)
	}
	info, f, err := readBundleInfo(plain)
	if err != nil || info != nil || f != nil {
		t.Fatalf("expected nil for plain file, got info=%v f=%v err=%v", info, f, err)
	}

	// Valid magic but invalid bounds returns error
	corrupt := filepath.Join(t.TempDir(), "corrupt.exe")
	trailer := make([]byte, bundleTrailerSize)
	copy(trailer[0:8], bundleMagic)
	binary.LittleEndian.PutUint64(trailer[8:16], 9999)
	binary.LittleEndian.PutUint64(trailer[16:24], 9999)
	binary.LittleEndian.PutUint64(trailer[56:64], bundleFormatVersion)
	if err := os.WriteFile(corrupt, trailer, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, _, err := readBundleInfo(corrupt); err == nil {
		t.Fatalf("expected error for corrupt trailer bounds")
	}
}

func TestSanitizeZipPathRejectsTraversal(t *testing.T) {
	for _, bad := range []string{"../evil.exe", "a/../../evil.exe", "C:/Windows/evil.exe"} {
		if _, err := sanitizeZipPath(bad); err == nil {
			t.Fatalf("expected traversal error for %q", bad)
		}
	}
	got, err := sanitizeZipPath(`ui\_nuxt\app.js`)
	if err != nil || !strings.EqualFold(got, "ui/_nuxt/app.js") {
		t.Fatalf("unexpected sanitized path: %q err=%v", got, err)
	}
}

func TestEnsureBundleExtractedRejectsChecksumMismatch(t *testing.T) {
	exe, _ := buildFakeSFX(t, basePayload("v1"))
	info, f, err := readBundleInfo(exe)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	info.SHA256 = strings.Repeat("0", 64)
	if _, err := ensureBundleExtracted(info, f, t.TempDir(), nil); err == nil || !strings.Contains(err.Error(), "checksum mismatch") {
		t.Fatalf("expected checksum mismatch error, got %v", err)
	}
}

func TestIsPortableDir(t *testing.T) {
	dir := t.TempDir()
	if isPortableDir(dir) {
		t.Fatalf("empty dir should not be portable")
	}
	_ = os.MkdirAll(filepath.Join(dir, "bin"), 0o755)
	_ = os.MkdirAll(filepath.Join(dir, "scripts"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "bin", "mihomo.exe"), []byte("x"), 0o644)
	_ = os.WriteFile(filepath.Join(dir, "scripts", "auto_sync.py"), []byte("x"), 0o644)
	if !isPortableDir(dir) {
		t.Fatalf("dir with bin/mihomo.exe and scripts/auto_sync.py should be portable")
	}
}
