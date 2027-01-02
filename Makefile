# HearthPilot-Client Build & Release Makefile
# Separates Local macOS (persistent Apple Development signing so TCC permissions survive rebuilds),
# Remote / CI macOS Release (dedicated release identity + optional CI keychain),
# and Windows packaging (NSIS + Portable).

APP_NAME := HearthPilot-Client
BUNDLE_ID := com.hearthpilot.client
INSTALL_DIR := /Applications/$(APP_NAME).app
DESKTOP_DIR := desktop
FRONTEND_DIR := frontend
RELEASE_MAC_DIR := $(DESKTOP_DIR)/release/mac-arm64
MAC_APP_BUNDLE := $(RELEASE_MAC_DIR)/$(APP_NAME).app
DIST_DIR := dist
DIST_MAC_DIR := $(DIST_DIR)/mac
DIST_WIN_DIR := $(DIST_DIR)/win
LSREGISTER := /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

# --- Signing Configuration (mirrors voice-input-method-mac convention) ---
# Local builds auto-detect your machine's "Apple Development" certificate so macOS
# Accessibility & Screen Recording permissions stay valid across rebuilds.
DETECTED_DEVELOPMENT_CODE_SIGN_IDENTITY := $(shell security find-identity -v -p codesigning 2>/dev/null | awk -F\" '/Apple Development/ { print $$2; exit }')
DEVELOPMENT_CODE_SIGN_IDENTITY ?= $(if $(DETECTED_DEVELOPMENT_CODE_SIGN_IDENTITY),$(DETECTED_DEVELOPMENT_CODE_SIGN_IDENTITY),-)

# Remote / CI release builds require an explicit release signing identity
# (e.g. "Developer ID Application: ..." or "HearthPilot-Client Release Signing"),
# unless ALLOW_ADHOC_RELEASE=1 is passed explicitly.
RELEASE_CODE_SIGN_IDENTITY ?= HearthPilot-Client Release Signing
RELEASE_KEYCHAIN_PATH ?=
ALLOW_ADHOC_RELEASE ?= 0
CODE_SIGN_IDENTITY ?= $(DEVELOPMENT_CODE_SIGN_IDENTITY)

LOCAL_ENV_FILE ?= .env.local
ifneq ($(wildcard $(LOCAL_ENV_FILE)),)
include $(LOCAL_ENV_FILE)
endif

.PHONY: help test test-py test-fe web signing-info \
	submodule-init apply-patches apply-patches-status export-pilot-patch \
	upstream-check sync-pilot sync-arriver-dry sync-arriver arriver-diff \
	build-mac-local install-mac run-mac dmg-mac-local reset-mac-tcc \
	require-release-signing-identity release-mac ci-mac \
	pack-win-local build-win-local run-win verify-win-manifest release-win ci-win \
	clean

WIN_LOCAL_UNSIGNED ?= 0

help:
	@echo "HearthPilot-Client Makefile Targets"
	@echo ""
	@echo "  开发与测试:"
	@echo "    make test               运行全部 Python 单测 + 浮窗单测 + 前端构建检查"
	@echo "    make test-py            运行全部 Python 回归测试 (pytest)"
	@echo "    make test-fe            运行前端浮窗逻辑单测 (matchOverlay.test.mjs)"
	@echo "    make web                构建前端并同步到 desktop/web-dist"
	@echo "    make signing-info       查看本机检测到的签名证书与已安装 App 签名信息"
	@echo ""
	@echo "  本地 macOS（固定 Apple Development 签名，重打包不掉辅助功能/录屏权限）:"
	@echo "    make build-mac-local    快速打包本地签名版 .app（跳过 DMG 压缩）"
	@echo "    make install-mac        本地签名打包 + ditto 安装到 /Applications/HearthPilot-Client.app"
	@echo "    make run-mac            install-mac 并启动 HearthPilot-Client"
	@echo "    make dmg-mac-local      本地签名打包 .dmg + .zip（含 sha256）"
	@echo "    make reset-mac-tcc      重置本机 HearthPilot-Client 的辅助功能/录屏权限（测新手引导用）"
	@echo ""
	@echo "  远端 / CI 流水线 macOS（与本地签名隔离）:"
	@echo "    make release-mac        使用 RELEASE_CODE_SIGN_IDENTITY 打包发布版 macOS DMG/ZIP + sha256"
	@echo "    make ci-mac             CI 流水线入口：先跑测试再打包发布版 macOS（支持 RELEASE_KEYCHAIN_PATH）"
	@echo ""
	@echo "  Windows 端（本地或 CI Windows Runner）:"
	@echo "    make pack-win-local     快速打包本地未签名 Windows 解压版（win-unpacked）并核验 UAC 清单"
	@echo "    make build-win-local    打包本地 Windows NSIS 安装包 + Portable 便携版（免符号链接权限）"
	@echo "    make run-win            打包本地 win-unpacked 并启动 HearthPilot-Client.exe（标准权限按需提权）"
	@echo "    make verify-win-manifest 校验 Windows EXE 清单为 asInvoker（按需提权）"
	@echo "    make release-win        打包 Windows 发布产物并汇总到 dist/win/（含 SHA256SUMS.txt）"
	@echo "    make ci-win             CI 流水线入口：跑全部单测并打包 Windows 发布产物"
	@echo ""
	@echo "  上游仓库追踪与补丁管理 (HearthPilot submodule + hslegend-arriver 三方合并):"
	@echo "    make submodule-init     初始化 HearthPilot submodule 并自动应用本地补丁"
	@echo "    make apply-patches      幂等应用 patches/HearthPilot/*.patch"
	@echo "    make export-pilot-patch NAME=xxx  导出 HearthPilot 当前改动为新补丁"
	@echo "    make upstream-check     检查 HearthPilot 与 Gitee hslegend-arriver 上游更新"
	@echo "    make sync-pilot         更新 HearthPilot submodule 至最新并自动重放补丁"
	@echo "    make sync-arriver-dry   预演 Gitee hslegend-arriver 三方合并（不改动文件）"
	@echo "    make sync-arriver       执行 Gitee hslegend-arriver 三方合并并更新 UPSTREAM.json"
	@echo "    make arriver-diff       查看当前 hslegend-arriver 相对上游基线的全部本地改动"
	@echo ""
	@echo "  清理:"
	@echo "    make clean              清理 frontend/dist、desktop/web-dist、desktop/release、dist"

# ----------------------------------------------------------------------
# Testing & Web Build
# ----------------------------------------------------------------------
test-py:
	@echo "🧪 Running Python unit tests (all SDK packages + template + app regression suite)..."
	uv run --no-sync pytest packages/hpc-protocol/tests packages/hpc-strategies/tests packages/hpc-sim-pilot/tests packages/hpc-operator/tests packages/hpc-strategy-template/tests tests -q

test-fe:
	@echo "🧪 Running Frontend & Desktop unit tests..."
	node --experimental-strip-types --test $(FRONTEND_DIR)/tests/matchOverlay.test.mjs $(FRONTEND_DIR)/tests/arenaOverlay.test.mjs $(FRONTEND_DIR)/tests/arenaLaunch.test.mjs $(FRONTEND_DIR)/tests/controlPillOverlay.test.mjs $(FRONTEND_DIR)/tests/devMode.test.mjs $(FRONTEND_DIR)/tests/windowsBootstrap.test.mjs $(FRONTEND_DIR)/tests/hearthstoneArt.test.mjs $(FRONTEND_DIR)/tests/rpcBridge.test.mjs $(FRONTEND_DIR)/tests/renderGuard.test.mjs $(FRONTEND_DIR)/tests/bundledRuntime.test.mjs $(FRONTEND_DIR)/tests/sampleLibrary.test.mjs $(FRONTEND_DIR)/tests/userAgreement.test.mjs $(FRONTEND_DIR)/tests/trackerOverlay.test.mjs $(FRONTEND_DIR)/tests/replaySandtable3d.test.mjs

web:
	@echo "🎨 Building React WebUI & syncing to $(DESKTOP_DIR)/web-dist..."
	pnpm --dir $(DESKTOP_DIR) run build:web

test: test-py test-fe web
	@echo "✅ All checks passed."

signing-info:
	@echo "Detected local Apple Development identity : $(DEVELOPMENT_CODE_SIGN_IDENTITY)"
	@echo "Active CODE_SIGN_IDENTITY                 : $(CODE_SIGN_IDENTITY)"
	@echo "Configured RELEASE_CODE_SIGN_IDENTITY     : $(RELEASE_CODE_SIGN_IDENTITY)"
	@echo "Configured RELEASE_KEYCHAIN_PATH          : $(if $(RELEASE_KEYCHAIN_PATH),$(RELEASE_KEYCHAIN_PATH),(default login keychain))"
	@echo ""
	@if [ -d "$(INSTALL_DIR)" ]; then \
		echo "Installed app signature ($(INSTALL_DIR)):"; \
		codesign -dv --verbose=2 "$(INSTALL_DIR)" 2>&1 | grep -E "Authority=|Identifier=|TeamIdentifier=|Signature=|CDHash=|Designated" || true; \
		codesign -d -r- "$(INSTALL_DIR)" 2>&1 || true; \
	else \
		echo "Installed app not found at $(INSTALL_DIR)"; \
	fi

# ----------------------------------------------------------------------
# Local macOS Packaging (Persistent Apple Development Cert)
# ----------------------------------------------------------------------
build-mac-local:
	@echo "🔏 [Local macOS] Signing with: $(DEVELOPMENT_CODE_SIGN_IDENTITY)"
	@CODE_SIGN_IDENTITY="$(DEVELOPMENT_CODE_SIGN_IDENTITY)" \
		pnpm --dir $(DESKTOP_DIR) run pack:mac
	@codesign --verify --deep --strict "$(MAC_APP_BUNDLE)"
	@echo "✅ Local macOS app ready: $(MAC_APP_BUNDLE)"

install-mac: build-mac-local
	@echo "📥 Installing $(APP_NAME).app to $(INSTALL_DIR)..."
	@osascript -e 'quit app "$(APP_NAME)"' 2>/dev/null || true
	@pkill -x "$(APP_NAME)" 2>/dev/null || true
	@sleep 0.5
	@rm -rf "$(INSTALL_DIR)"
	@ditto "$(MAC_APP_BUNDLE)" "$(INSTALL_DIR)"
	@codesign --verify --deep --strict "$(INSTALL_DIR)"
	@"$(LSREGISTER)" -f "$(INSTALL_DIR)" >/dev/null 2>&1 || true
	@echo "✅ Installed & verified: $(INSTALL_DIR)"

run-mac: install-mac
	@echo "🚀 Launching $(INSTALL_DIR)..."
	@open -a "$(INSTALL_DIR)"

dmg-mac-local:
	@echo "💿 [Local macOS DMG] Signing with: $(DEVELOPMENT_CODE_SIGN_IDENTITY)"
	@CODE_SIGN_IDENTITY="$(DEVELOPMENT_CODE_SIGN_IDENTITY)" \
		pnpm --dir $(DESKTOP_DIR) run dist:mac
	@mkdir -p "$(DIST_MAC_DIR)"
	@cp -f "$(DESKTOP_DIR)"/release/$(APP_NAME)-*-arm64.dmg "$(DIST_MAC_DIR)/"
	@cp -f "$(DESKTOP_DIR)"/release/$(APP_NAME)-*-arm64-mac.zip "$(DIST_MAC_DIR)/"
	@cd "$(DIST_MAC_DIR)" && shasum -a 256 $(APP_NAME)-*-arm64.dmg $(APP_NAME)-*-arm64-mac.zip > SHA256SUMS.txt
	@echo "✅ Local macOS DMG/ZIP ready in $(DIST_MAC_DIR)/"

reset-mac-tcc:
	@echo "🧹 Resetting macOS TCC permissions for $(BUNDLE_ID)..."
	@tccutil reset Accessibility "$(BUNDLE_ID)" || true
	@tccutil reset ScreenCapture "$(BUNDLE_ID)" || true
	@tccutil reset AppleEvents "$(BUNDLE_ID)" || true
	@echo "✅ TCC permissions reset."

# ----------------------------------------------------------------------
# Remote / CI macOS Release Packaging (Isolated Release Identity)
# ----------------------------------------------------------------------
require-release-signing-identity:
	@if [ "$(ALLOW_ADHOC_RELEASE)" = "1" ]; then \
		echo "⚠️  ALLOW_ADHOC_RELEASE=1 enabled: allowing ad-hoc signing for CI preview build."; \
	else \
		test -n "$(RELEASE_CODE_SIGN_IDENTITY)" || (echo "❌ RELEASE_CODE_SIGN_IDENTITY is required for release packaging" && exit 2); \
		test "$(RELEASE_CODE_SIGN_IDENTITY)" != "-" || (echo "❌ Ad-hoc signing (-) is forbidden for release packaging (set ALLOW_ADHOC_RELEASE=1 to override)" && exit 2); \
		if [ -n "$(RELEASE_KEYCHAIN_PATH)" ]; then \
			test -f "$(RELEASE_KEYCHAIN_PATH)" || (echo "❌ Release keychain not found: $(RELEASE_KEYCHAIN_PATH)" && exit 2); \
			security find-identity -v -p codesigning "$(RELEASE_KEYCHAIN_PATH)" 2>/dev/null | grep -F -- "$(RELEASE_CODE_SIGN_IDENTITY)" >/dev/null || (echo "❌ Release identity not found in $(RELEASE_KEYCHAIN_PATH): $(RELEASE_CODE_SIGN_IDENTITY)" && exit 2); \
		else \
			security find-identity -v -p codesigning 2>/dev/null | grep -F -- "$(RELEASE_CODE_SIGN_IDENTITY)" >/dev/null || (echo "❌ Release identity not found in keychain: $(RELEASE_CODE_SIGN_IDENTITY)" && exit 2); \
		fi; \
	fi

release-mac: require-release-signing-identity
	@echo "📦 [Release macOS] Building DMG + ZIP with identity: $(if $(filter 1,$(ALLOW_ADHOC_RELEASE)),-,$(RELEASE_CODE_SIGN_IDENTITY))"
	@CODE_SIGN_IDENTITY="$(if $(filter 1,$(ALLOW_ADHOC_RELEASE)),-,$(RELEASE_CODE_SIGN_IDENTITY))" \
		RELEASE_KEYCHAIN_PATH="$(RELEASE_KEYCHAIN_PATH)" \
		pnpm --dir $(DESKTOP_DIR) run dist:mac
	@codesign --verify --deep --strict "$(MAC_APP_BUNDLE)"
	@mkdir -p "$(DIST_MAC_DIR)"
	@cp -f "$(DESKTOP_DIR)"/release/$(APP_NAME)-*-arm64.dmg "$(DIST_MAC_DIR)/"
	@cp -f "$(DESKTOP_DIR)"/release/$(APP_NAME)-*-arm64-mac.zip "$(DIST_MAC_DIR)/"
	@cd "$(DIST_MAC_DIR)" && shasum -a 256 $(APP_NAME)-*-arm64.dmg $(APP_NAME)-*-arm64-mac.zip > SHA256SUMS.txt
	@echo "✅ Release macOS artifacts ready in $(DIST_MAC_DIR)/"

ci-mac: test-py test-fe release-mac
	@echo "✅ CI macOS pipeline complete."

# ----------------------------------------------------------------------
# Windows Packaging (NSIS Installer + Portable EXE + UAC Manifest Check)
# ----------------------------------------------------------------------
pack-win-local:
	@echo "🪟 [Local Windows] Building unpacked directory (win-unpacked)..."
	pnpm --dir $(DESKTOP_DIR) run pack:win:local
	@$(MAKE) verify-win-manifest
	@echo "✅ Local Windows unpacked app ready: $(DESKTOP_DIR)/release/win-unpacked/$(APP_NAME).exe"

build-win-local:
	@echo "🪟 [Local Windows] Building NSIS installer & Portable EXE (unsigned local mode)..."
	pnpm --dir $(DESKTOP_DIR) run dist:win:local
	@$(MAKE) verify-win-manifest
	@echo "✅ Local Windows artifacts built in $(DESKTOP_DIR)/release/"

run-win: pack-win-local
	@echo "🚀 Launching $(DESKTOP_DIR)/release/win-unpacked/$(APP_NAME).exe (with UAC manifest)..."
	@powershell.exe -NoProfile -Command "Start-Process explorer.exe -ArgumentList ('\"' + (Resolve-Path '$(DESKTOP_DIR)/release/win-unpacked/$(APP_NAME).exe').Path + '\"')"

verify-win-manifest:
	@echo "🔐 Verifying embedded asInvoker (on-demand UAC) manifest in Windows binaries..."
	@uv run --no-sync python -c "import glob, sys; files = [p for p in ['$(DESKTOP_DIR)/release/win-unpacked/$(APP_NAME).exe', *glob.glob('$(DESKTOP_DIR)/release/$(APP_NAME)-Portable-*-win-x64.exe')] if __import__('os').path.isfile(p)]; assert files, 'No Windows binaries found to verify'; bad = [p for p in files if b'requireAdministrator' in open(p, 'rb').read()]; [print(f'  OK asInvoker (on-demand UAC): {p}') for p in files if p not in bad]; sys.exit(f'Unexpected requireAdministrator manifest in: {bad}') if bad else None"

release-win:
	@echo "📦 [Release Windows] Building NSIS installer & Portable EXE..."
	@if [ "$(WIN_LOCAL_UNSIGNED)" = "1" ]; then \
		pnpm --dir $(DESKTOP_DIR) run dist:win:local; \
	else \
		pnpm --dir $(DESKTOP_DIR) run dist:win; \
	fi
	@$(MAKE) verify-win-manifest
	@mkdir -p "$(DIST_WIN_DIR)"
	@cp -f "$(DESKTOP_DIR)"/release/$(APP_NAME)-Setup-*-win-x64.exe "$(DIST_WIN_DIR)/"
	@cp -f "$(DESKTOP_DIR)"/release/$(APP_NAME)-Portable-*-win-x64.exe "$(DIST_WIN_DIR)/"
	@uv run --no-sync python -c "import glob, hashlib, os; files = sorted(glob.glob('$(DIST_WIN_DIR)/*.exe')); lines = [f'{hashlib.sha256(open(f, \"rb\").read()).hexdigest()}  {os.path.basename(f)}' for f in files]; open('$(DIST_WIN_DIR)/SHA256SUMS.txt', 'w', encoding='utf-8', newline='\n').write('\n'.join(lines) + '\n'); print('\n'.join(lines))"
	@echo "✅ Release Windows artifacts ready in $(DIST_WIN_DIR)/"

ci-win: test-py test-fe release-win
	@echo "✅ CI Windows pipeline complete."

# ----------------------------------------------------------------------
# Upstream Submodule & 3-Way Merge Sync
# ----------------------------------------------------------------------
submodule-init:
	@echo "📦 Initializing HearthPilot submodule & applying local patches..."
	git submodule update --init --recursive
	python3 scripts/apply_patches.py apply

apply-patches:
	python3 scripts/apply_patches.py apply

apply-patches-status:
	python3 scripts/apply_patches.py status

export-pilot-patch:
	@test -n "$(NAME)" || (echo "❌ Usage: make export-pilot-patch NAME=fix-description" && exit 2)
	python3 scripts/apply_patches.py export --name "$(NAME)"

upstream-check:
	python3 scripts/sync_upstream.py check

sync-pilot:
	python3 scripts/sync_upstream.py sync-pilot

sync-arriver-dry:
	python3 scripts/sync_upstream.py sync-arriver --dry-run

sync-arriver:
	python3 scripts/sync_upstream.py sync-arriver

arriver-diff:
	python3 scripts/sync_upstream.py arriver-diff

# ----------------------------------------------------------------------
# Cleanup
# ----------------------------------------------------------------------
clean:
	@echo "🧹 Cleaning build outputs..."
	rm -rf "$(FRONTEND_DIR)/dist" "$(DESKTOP_DIR)/web-dist" "$(DESKTOP_DIR)/release" "$(DIST_DIR)"
	@echo "✅ Clean complete."
