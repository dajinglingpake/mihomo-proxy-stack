package main

import (
	"archive/zip"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

const (
	bundleMagic         = "MHSTK001"
	bundleTrailerSize   = 64
	bundleFormatVersion = uint64(1)
	stampFileName       = ".bundle-fingerprint.json"
)

type bundleInfo struct {
	Offset  uint64
	Length  uint64
	SHA256  string
	Version uint64
}

type bundleStamp struct {
	SHA256      string `json:"sha256"`
	Format      uint64 `json:"format"`
	ExtractedAt string `json:"extractedAt"`
}

func readBundleInfo(exePath string) (*bundleInfo, *os.File, error) {
	f, err := os.Open(exePath)
	if err != nil {
		return nil, nil, err
	}
	st, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return nil, nil, err
	}
	if st.Size() < bundleTrailerSize {
		_ = f.Close()
		return nil, nil, nil
	}
	trailer := make([]byte, bundleTrailerSize)
	if _, err := f.ReadAt(trailer, st.Size()-bundleTrailerSize); err != nil {
		_ = f.Close()
		return nil, nil, err
	}
	if string(trailer[0:8]) != bundleMagic {
		_ = f.Close()
		return nil, nil, nil
	}
	offset := binary.LittleEndian.Uint64(trailer[8:16])
	length := binary.LittleEndian.Uint64(trailer[16:24])
	sum := hex.EncodeToString(trailer[24:56])
	version := binary.LittleEndian.Uint64(trailer[56:64])
	if version != bundleFormatVersion {
		_ = f.Close()
		return nil, nil, fmt.Errorf("unsupported bundle format version: %d", version)
	}
	fileSize := uint64(st.Size())
	if length == 0 || offset > fileSize || length > fileSize-offset || fileSize-offset-length != bundleTrailerSize {
		_ = f.Close()
		return nil, nil, errors.New("corrupted bundle trailer bounds")
	}
	return &bundleInfo{
		Offset:  offset,
		Length:  length,
		SHA256:  sum,
		Version: version,
	}, f, nil
}

func isPortableDir(dir string) bool {
	if _, err := os.Stat(filepath.Join(dir, "bin", "mihomo.exe")); err != nil {
		return false
	}
	if _, err := os.Stat(filepath.Join(dir, "scripts", "auto_sync.py")); err != nil {
		return false
	}
	return true
}

func defaultDataDir() string {
	if runtime.GOOS == "windows" {
		if base := strings.TrimSpace(os.Getenv("LOCALAPPDATA")); base != "" {
			return filepath.Join(base, "MihomoStack")
		}
	}
	if cache, err := os.UserCacheDir(); err == nil && cache != "" {
		return filepath.Join(cache, "MihomoStack")
	}
	if home, err := os.UserHomeDir(); err == nil && home != "" {
		return filepath.Join(home, ".mihomo-stack")
	}
	return "MihomoStack"
}

func isRuntimeComplete(rootDir string) bool {
	required := []string{
		filepath.Join("bin", "mihomo.exe"),
		filepath.Join("bin", "node", "node.exe"),
		filepath.Join("bin", "python", "python.exe"),
		filepath.Join("scripts", "auto_sync.py"),
		filepath.Join("ui", "index.html"),
		filepath.Join("sub-store", "sub-store.bundle.js"),
	}
	for _, rel := range required {
		info, err := os.Stat(filepath.Join(rootDir, rel))
		if err != nil || info.IsDir() || info.Size() == 0 {
			return false
		}
	}
	return true
}

func readBundleStamp(rootDir string) (*bundleStamp, error) {
	data, err := os.ReadFile(filepath.Join(rootDir, stampFileName))
	if err != nil {
		return nil, err
	}
	var stamp bundleStamp
	if err := json.Unmarshal(data, &stamp); err != nil {
		return nil, err
	}
	return &stamp, nil
}

func writeBundleStamp(rootDir, sha string) error {
	stamp := bundleStamp{
		SHA256:      sha,
		Format:      bundleFormatVersion,
		ExtractedAt: time.Now().Format(time.RFC3339),
	}
	data, err := json.MarshalIndent(stamp, "", "  ")
	if err != nil {
		return err
	}
	tmp := filepath.Join(rootDir, stampFileName+".tmp")
	final := filepath.Join(rootDir, stampFileName)
	if err := os.WriteFile(tmp, data, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, final)
}

func bundleNeedsExtract(info *bundleInfo, rootDir string) bool {
	stamp, err := readBundleStamp(rootDir)
	if err != nil || stamp.SHA256 != info.SHA256 {
		return true
	}
	return !isRuntimeComplete(rootDir)
}

func sanitizeZipPath(name string) (string, error) {
	clean := strings.ReplaceAll(name, "\\", "/")
	clean = path.Clean(strings.TrimPrefix(clean, "/"))
	if clean == "." || clean == "" {
		return "", nil
	}
	if strings.HasPrefix(clean, "../") || clean == ".." || strings.Contains(clean, "/../") {
		return "", fmt.Errorf("unsafe zip path: %q", name)
	}
	if len(clean) >= 2 && clean[1] == ':' {
		return "", fmt.Errorf("drive-qualified zip path: %q", name)
	}
	return clean, nil
}

func isProtectedUserPath(rel string) bool {
	lower := strings.ToLower(rel)
	if strings.HasPrefix(lower, "sub-store-data/") || lower == "sub-store-data" {
		return true
	}
	if strings.HasPrefix(lower, "logs/") || lower == "logs" {
		return true
	}
	if strings.HasPrefix(lower, "config/") {
		base := path.Base(lower)
		if strings.Contains(base, ".local.") || base == "generated.yaml" || base == "cache.db" || base == ".env" {
			return true
		}
	}
	return false
}

func isGeoDataPath(rel string) bool {
	switch strings.ToLower(rel) {
	case "config/country.mmdb", "config/geoip.metadb", "config/geosite.dat":
		return true
	default:
		return false
	}
}

func isManagedRuntimeRoot(top string) bool {
	switch top {
	case "bin", "scripts", "ui", "sub-store":
		return true
	default:
		return false
	}
}

func writeZipFile(zf *zip.File, dest string) error {
	if err := os.MkdirAll(filepath.Dir(dest), 0o755); err != nil {
		return err
	}
	rc, err := zf.Open()
	if err != nil {
		return err
	}
	defer rc.Close()

	mode := zf.Mode().Perm()
	if mode == 0 {
		mode = 0o644
	}
	out, err := os.OpenFile(dest, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, mode)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, rc); err != nil {
		_ = out.Close()
		return err
	}
	return out.Close()
}

func ensureBundleExtracted(info *bundleInfo, f *os.File, targetDir string, cancelled func() bool) (bool, error) {
	if !bundleNeedsExtract(info, targetDir) {
		return false, nil
	}
	if err := os.MkdirAll(targetDir, 0o755); err != nil {
		return false, fmt.Errorf("create data dir: %w", err)
	}

	// Verify embedded payload SHA-256 before unpacking.
	sr := io.NewSectionReader(f, int64(info.Offset), int64(info.Length))
	h := sha256.New()
	if _, err := io.Copy(h, sr); err != nil {
		return false, fmt.Errorf("verify bundle checksum: %w", err)
	}
	actual := hex.EncodeToString(h.Sum(nil))
	if actual != info.SHA256 {
		return false, fmt.Errorf("bundle checksum mismatch: expected %s, got %s", info.SHA256, actual)
	}
	if cancelled != nil && cancelled() {
		return false, errors.New("extraction cancelled")
	}

	zr, err := zip.NewReader(io.NewSectionReader(f, int64(info.Offset), int64(info.Length)), int64(info.Length))
	if err != nil {
		return false, fmt.Errorf("open embedded zip: %w", err)
	}

	stageRoot := filepath.Join(targetDir, ".extract-tmp")
	oldRoot := filepath.Join(targetDir, ".extract-old")
	_ = os.RemoveAll(stageRoot)
	_ = os.RemoveAll(oldRoot)
	defer func() {
		_ = os.RemoveAll(stageRoot)
		_ = os.RemoveAll(oldRoot)
	}()

	touchedRuntimeRoots := make(map[string]bool)

	for _, zf := range zr.File {
		if cancelled != nil && cancelled() {
			return false, errors.New("extraction cancelled")
		}
		rel, err := sanitizeZipPath(zf.Name)
		if err != nil {
			return false, err
		}
		if rel == "" {
			continue
		}
		if isProtectedUserPath(rel) {
			continue
		}

		top, _, _ := strings.Cut(rel, "/")
		if zf.FileInfo().IsDir() {
			if isManagedRuntimeRoot(top) {
				touchedRuntimeRoots[top] = true
				_ = os.MkdirAll(filepath.Join(stageRoot, filepath.FromSlash(rel)), 0o755)
			} else {
				_ = os.MkdirAll(filepath.Join(targetDir, filepath.FromSlash(rel)), 0o755)
			}
			continue
		}

		if isManagedRuntimeRoot(top) {
			touchedRuntimeRoots[top] = true
			dest := filepath.Join(stageRoot, filepath.FromSlash(rel))
			if err := writeZipFile(zf, dest); err != nil {
				return false, fmt.Errorf("extract %s: %w", rel, err)
			}
			continue
		}

		dest := filepath.Join(targetDir, filepath.FromSlash(rel))
		if isGeoDataPath(rel) {
			if st, err := os.Stat(dest); err == nil && st.Size() > 0 {
				continue
			}
		}
		tmpDest := dest + ".tmp"
		if err := writeZipFile(zf, tmpDest); err != nil {
			_ = os.Remove(tmpDest)
			return false, fmt.Errorf("extract %s: %w", rel, err)
		}
		if err := os.Rename(tmpDest, dest); err != nil {
			_ = os.Remove(tmpDest)
			return false, fmt.Errorf("replace %s: %w", rel, err)
		}
	}

	// Atomically swap managed runtime directories so stale files from old versions are removed.
	for _, root := range []string{"bin", "scripts", "ui", "sub-store"} {
		if !touchedRuntimeRoots[root] {
			continue
		}
		newPath := filepath.Join(stageRoot, root)
		curPath := filepath.Join(targetDir, root)
		oldPath := filepath.Join(oldRoot, root)
		if _, err := os.Stat(newPath); err != nil {
			continue
		}
		if _, err := os.Stat(curPath); err == nil {
			if err := os.MkdirAll(oldRoot, 0o755); err != nil {
				return false, err
			}
			if err := os.Rename(curPath, oldPath); err != nil {
				return false, fmt.Errorf("backup old %s: %w", root, err)
			}
		}
		if err := os.Rename(newPath, curPath); err != nil {
			// Roll back old directory if swap failed.
			if _, restoreErr := os.Stat(oldPath); restoreErr == nil {
				_ = os.Rename(oldPath, curPath)
			}
			return false, fmt.Errorf("activate new %s: %w", root, err)
		}
	}

	for _, dir := range []string{"config", "sub-store-data", "logs"} {
		if err := os.MkdirAll(filepath.Join(targetDir, dir), 0o755); err != nil {
			return false, err
		}
	}
	if err := writeBundleStamp(targetDir, info.SHA256); err != nil {
		return false, fmt.Errorf("write fingerprint stamp: %w", err)
	}
	return true, nil
}
