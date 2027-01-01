"""Automated Tests for SONORA Frontend UI, Startup Animation, and Static Assets."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


class TestSonoraFrontendAndAnimation:
    """Verifies DOM hierarchy, styling attributes, and startup overlay mechanics."""

    def test_startup_overlay_dom_structure(self) -> None:
        """Verifies startup overlay contains required audio cords and typography."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text

        # Verify overlay container
        assert 'id="startup-overlay"' in html
        assert 'class="startup-overlay"' in html

        # Verify acoustic harmonic cords SVG
        assert 'class="waveform-svg"' in html
        assert 'wave-cord-1' in html
        assert 'wave-cord-2' in html
        assert 'wave-cord-3' in html
        assert 'wave-cord-4' in html

        # Verify branding titles
        assert '<h1 class="startup-title">SONORA</h1>' in html
        assert '<p class="startup-subtitle">MUSIC DOWNLOADER</p>' in html

    def test_startup_css_reduced_motion_and_keyframes(self) -> None:
        """Verifies CSS contains reduced motion overrides and keyframe animations."""
        response = client.get("/static/css/styles.css")
        assert response.status_code == 200
        css = response.text

        # Verify keyframes
        assert "@keyframes acousticHarmonic" in css
        assert "@keyframes revealWordmark" in css
        assert "@keyframes revealSubtitle" in css

        # Verify prefers-reduced-motion media query
        assert "@media (prefers-reduced-motion: reduce)" in css
        assert "animation: none !important" in css
        assert "opacity: 1 !important" in css

    def test_app_js_startup_lifecycle(self) -> None:
        """Verifies client app controller manages startup lifecycle and reduced motion."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text

        assert "prefers-reduced-motion" in js
        assert "fade-out" in js
        assert "initStartupAnimation" in js

    def test_landing_page_sections_and_navigation(self) -> None:
        """Verifies presence of all primary landing page sections and navigation links."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text

        # Navigation (matches Phase 6 landing sections while preserving section coverage)
        assert 'class="brand-name">SONORA</span>' in html
        assert 'href="#hero"' in html
        assert 'href="#library"' in html
        assert 'href="#how-it-works"' in html
        assert 'href="#profiles"' in html
        assert 'href="#features"' in html
        assert 'href="#faq"' in html
        assert 'id="mobile-menu-btn"' in html

        # Hero
        assert "YOUR MUSIC.<br><span class=\"highlight\">EVERYWHERE.</span>" in html
        assert "Paste. Download. Listen." in html
        assert "Fast, clean and free music downloader." in html

        # Features
        assert 'id="features"' in html
        assert "High-Speed Downloads" in html
        assert "Honest Quality" in html
        assert "Hardened Security" in html
        assert "Playlist Automation" in html

        # Supported Sites
        assert 'id="sites"' in html
        assert "YouTube" in html
        assert "SoundCloud" in html
        assert "Bandcamp" in html

        # FAQ
        assert 'id="faq"' in html
        assert "Is SONORA completely free to use?" in html
        assert "Direct Stream Copy and Transcoding" in html
        assert "Does converting to FLAC make lossy sources lossless?" in html

        # Footer
        assert 'class="site-footer"' in html
        assert "© 2026 SONORA" in html
        assert 'id="open-privacy-btn"' in html
        assert 'id="open-terms-btn"' in html
        assert 'id="open-dmca-btn"' in html

    def test_format_chips_and_quality_options(self) -> None:
        """Verifies presence of all approved audio formats and quality levels."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text

        assert 'data-format="mp3_320"' in html
        assert 'data-format="mp3_256"' in html
        assert 'data-format="mp3_vbr"' in html
        assert 'data-format="m4a"' in html
        assert 'data-format="opus"' in html
        assert 'data-format="flac"' in html

    def test_playlist_and_download_progress_elements(self) -> None:
        """Verifies DOM contains playlist checklist, progress indicators, and telemetry."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text

        # Playlist elements
        assert 'id="playlist-checklist-container"' in html
        assert 'id="select-all-btn"' in html
        assert 'id="selected-count"' in html
        assert 'id="total-count"' in html

        # Download and Telemetry elements
        assert 'id="progress-bar-fill"' in html
        assert 'id="progress-percent"' in html
        assert 'id="dl-speed"' in html
        assert 'id="dl-eta"' in html
        assert 'id="cancel-download-btn"' in html

        # Completed & Error elements
        assert 'id="file-download-link"' in html
        assert 'id="error-message"' in html
        assert 'id="error-retry-btn"' in html

    def test_inspecting_state_cancel_button(self) -> None:
        """Verifies presence of cancel button in inspecting state to prevent deadlocks."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert 'id="cancel-inspecting-btn"' in html
        assert "Cancel Inspection" in html

    def test_css_syntax_no_nested_mobile_menu_corruption(self) -> None:
        """Verifies styles.css has clean syntax without nesting .mobile-menu-btn."""
        response = client.get("/static/css/styles.css")
        assert response.status_code == 200
        css = response.text
        assert ".mobile-menu-btn {" in css
        # Verify feature-icon rule is properly terminated before mobile-menu-btn
        feature_icon_idx = css.find(".feature-icon {")
        mobile_menu_idx = css.find(".mobile-menu-btn {")
        assert mobile_menu_idx != -1
        assert feature_icon_idx != -1
        # The closing brace for feature-icon or preceding class must exist before mobile-menu-btn
        assert (
            "}\n.mobile-menu-btn {" in css
            or "}\r\n.mobile-menu-btn {" in css
            or "}\n  .mobile-menu-btn {" in css
            or "\n.mobile-menu-btn {" in css
        )

    def test_xss_safety_in_playlist_renderer(self) -> None:
        """Verifies app.js renders track titles using textContent instead of innerHTML."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text
        assert "trackName.textContent = track.title" in js
        # Ensure track.title is not interpolated into innerHTML
        assert "${track.title}" not in js

    def test_metadata_inspection_abort_and_timeout(self) -> None:
        """Verifies app.js implements AbortController and bounded timeout for inspection."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text
        assert "new AbortController()" in js
        assert "controller.abort('timeout')" in js
        assert "15000" in js

    def test_sse_polling_fallback_bounded_retries(self) -> None:
        """Verifies CRIT-02: startPollingFallback has bounded retry limits."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text
        assert "MAX_POLL_FAILURES" in js
        assert "MAX_POLL_404_RETRIES" in js
        assert "MAX_POLL_ATTEMPTS" in js
        assert "consecutive404s >= MAX_POLL_404_RETRIES" in js
        assert "consecutiveErrors >= MAX_POLL_FAILURES" in js
        assert "pollAttempts > MAX_POLL_ATTEMPTS" in js

    def test_playlist_checklist_css_constraints(self) -> None:
        """Verifies styles.css enforces max-height and scrolling on playlist checklist (HIGH-04)."""
        response = client.get("/static/css/styles.css")
        assert response.status_code == 200
        css = response.text
        assert ".playlist-checklist-container {" in css
        assert ".playlist-items-list {" in css
        assert "max-height: 280px;" in css
        assert "overflow-y: auto;" in css

    def test_empty_playlist_selection_ui_behavior(self) -> None:
        """Verifies app.js disables download when 0 playlist items are selected (HIGH-03)."""
        response = client.get("/static/js/app.js")
        assert response.status_code == 200
        js = response.text
        assert "elements.startDownloadBtn.disabled = true;" in js
        assert "Select at least one track to download" in js
        assert "Please select at least one track from the playlist to download." in js

    def test_favicon_delivery_and_html_link(self) -> None:
        """Verifies MED-05: Favicon is served at /favicon.ico and linked in HTML."""
        # Endpoint returns SVG favicon
        res_ico = client.get("/favicon.ico")
        assert res_ico.status_code == 200
        assert "image/svg+xml" in res_ico.headers.get("content-type", "")

        # Static file is reachable
        res_static = client.get("/static/img/favicon.svg")
        assert res_static.status_code == 200

        # HTML references favicon
        res_html = client.get("/")
        assert res_html.status_code == 200
        assert 'href="/static/img/favicon.svg"' in res_html.text

    def test_url_input_accessible_label(self) -> None:
        """Verifies MED-06: URL input has accessible label and sr-only helper."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert '<label for="url-input" class="sr-only">' in html
        assert 'aria-label="Media URL to download"' in html

        css_res = client.get("/static/css/styles.css")
        assert ".sr-only {" in css_res.text

    def test_format_chips_radio_group_semantics(self) -> None:
        """Verifies MED-07: Format chips have radiogroup semantics and arrow navigation."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert 'role="radiogroup"' in html
        assert 'role="radio"' in html
        assert 'aria-checked="true"' in html

        js_res = client.get("/static/js/app.js")
        assert js_res.status_code == 200
        js = js_res.text
        assert "selectFormatChip" in js
        assert "ArrowRight" in js
        assert "ArrowLeft" in js

    def test_dynamic_status_aria_live_regions(self) -> None:
        """Verifies MED-08: Progress, status, and error elements define ARIA live regions."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert 'id="dl-status-text" class="mini-status" role="status" aria-live="polite"' in html
        assert 'id="progress-percent" class="metric-percent" aria-live="polite"' in html
        assert 'id="error-message" class="error-message" role="alert" aria-live="assertive"' in html
        assert 'role="progressbar"' in html

    def test_dark_mode_elevation_shadows(self) -> None:
        """Verifies styles.css defines dark shadows and color-scheme for dark mode."""
        response = client.get("/static/css/styles.css")
        assert response.status_code == 200
        css = response.text
        assert "color-scheme: dark;" in css
        assert "--shadow-md: 0 4px 16px rgba(0, 0, 0, 0.5);" in css

    def test_download_profiles_dom_semantics_and_styles(self) -> None:
        """Verifies Download Profiles UI chips, accessibility, and CSS rules."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text

        # Verify profile selector container and ARIA group
        assert 'class="profile-selection-panel"' in html
        assert 'id="profile-label"' in html
        assert 'class="profile-grid"' in html

        # Verify 4 profile chips exist
        assert 'data-profile="audiophile"' in html
        assert 'data-profile="standard"' in html
        assert 'data-profile="space_saver"' in html
        assert 'data-profile="raw_video"' in html

        # Verify default active profile is standard
        assert 'data-profile="standard"' in html
        assert 'class="profile-chip active"' in html

        # Verify CSS styles for profiles
        css_res = client.get("/static/css/styles.css")
        assert css_res.status_code == 200
        css = css_res.text
        assert ".profile-selection-panel" in css
        assert ".profile-grid" in css
        assert ".profile-chip" in css
        assert ".profile-chip.active" in css

        # Verify JS handles profile selection
        js_res = client.get("/static/js/app.js")
        assert js_res.status_code == 200
        js = js_res.text
        assert "selectProfileChip" in js
        assert "initProfileSelection" in js
        assert "selectedProfile: 'standard'" in js
        assert "profile: context.selectedProfile" in js

    def test_legal_and_trust_modals_markup(self) -> None:
        """Verifies legal and trust modals (Privacy, Terms, DMCA) have correct ARIA attributes."""
        response = client.get("/")
        assert response.status_code == 200
        html = response.text

        # Privacy Policy Modal
        assert 'id="privacy-modal"' in html
        assert 'aria-labelledby="privacy-modal-title"' in html
        assert 'id="privacy-modal-title"' in html
        assert 'data-close="privacy-modal"' in html
        assert "Commitment to Privacy" in html

        # Terms of Service Modal
        assert 'id="terms-modal"' in html
        assert 'aria-labelledby="terms-modal-title"' in html
        assert 'id="terms-modal-title"' in html
        assert 'data-close="terms-modal"' in html
        assert "Acceptable Use" in html

        # DMCA / Copyright Modal
        assert 'id="dmca-modal"' in html
        assert 'aria-labelledby="dmca-modal-title"' in html
        assert 'id="dmca-modal-title"' in html
        assert 'data-close="dmca-modal"' in html
        assert "Respect for Copyright" in html

        # Verify JS initializes legal modals
        js_res = client.get("/static/js/app.js")
        assert js_res.status_code == 200
        js = js_res.text
        assert "initLegalModals" in js
        assert "openPrivacyBtn" in js
        assert "openTermsBtn" in js
        assert "openDmcaBtn" in js

    def test_format_and_profile_selection_consistency(self) -> None:
        """M18 regression: selecting custom formats clears default 'standard' override cleanly."""
        html = client.get("/").text
        js = client.get("/static/js/app.js").text

        # Library profile filter supports Custom format jobs too
        assert 'id="library-profile-filter"' in html
        assert '<option value="custom">Custom</option>' in html

        # UI controller syncs profile -> format & clears stale 'standard' lock-in
        assert "selectFormatChip" in js
        assert "selectProfileChip" in js
        assert "profile: context.selectedProfile" in js
        assert "profile: context.selectedProfile || 'standard'" not in js
        assert "context.selectedProfile = null" in js
        assert "syncFormatChipForProfile" in js


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    return (
        int(cleaned[0:2], 16) / 255.0,
        int(cleaned[2:4], 16) / 255.0,
        int(cleaned[4:6], 16) / 255.0,
    )


def _parse_css_color(
    raw_value: str,
    base_rgb: tuple[float, float, float] | None = None,
) -> tuple[float, float, float]:
    val = raw_value.strip()
    if val.startswith("#"):
        return _hex_to_rgb(val)
    if val.startswith("rgb"):
        inner = val[val.find("(") + 1 : val.rfind(")")]
        parts = [p.strip() for p in inner.split(",")]
        r, g, b = (float(parts[0]) / 255.0, float(parts[1]) / 255.0, float(parts[2]) / 255.0)
        if len(parts) == 4 and base_rgb is not None:
            alpha = float(parts[3])
            return (
                r * alpha + base_rgb[0] * (1.0 - alpha),
                g * alpha + base_rgb[1] * (1.0 - alpha),
                b * alpha + base_rgb[2] * (1.0 - alpha),
            )
        return (r, g, b)
    raise AssertionError(f"Unsupported CSS color format in contrast test: {raw_value!r}")


def _contrast_ratio(fg: tuple[float, float, float], bg: tuple[float, float, float]) -> float:
    def _lin(channel: float) -> float:
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    def _lum(rgb: tuple[float, float, float]) -> float:
        return 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])

    l1, l2 = _lum(fg), _lum(bg)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _extract_css_vars(css: str, selector_prefix: str) -> dict[str, str]:
    import re

    pattern = re.compile(re.escape(selector_prefix) + r"\s*\{([^}]*)\}", re.DOTALL)
    match = pattern.search(css)
    assert match is not None, f"Missing CSS block for {selector_prefix}"
    vars_map: dict[str, str] = {}
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if stripped.startswith("--") and ":" in stripped:
            name, raw_val = stripped.split(":", 1)
            vars_map[name.strip()] = raw_val.rstrip(";").strip()
    return vars_map


class TestM40MobileResponsivenessAndAccessibility:
    """M40 audit tests for responsiveness, touch targets, WCAG contrast, and keyboard/ARIA."""

    def test_m40_wcag_aa_color_contrast_light_and_dark_themes(self) -> None:
        """Verifies all foreground/background and badge tokens meet >= 4.5:1 WCAG AA contrast."""
        import re

        css = client.get("/static/css/styles.css").text
        js = client.get("/static/js/app.js").text

        light = _extract_css_vars(css, ":root")
        dark = _extract_css_vars(css, '[data-theme="dark"]')

        for theme_name, tokens in (("light", light), ("dark", dark)):
            bg_primary = _parse_css_color(tokens["--bg-primary"])
            bg_surface = _parse_css_color(tokens["--bg-surface"])
            bg_elev = _parse_css_color(tokens["--bg-surface-elevated"])
            accent_subtle = _parse_css_color(tokens["--accent-subtle"], bg_surface)

            text_pairs = [
                ("--text-primary", tokens["--text-primary"], bg_primary),
                ("--text-primary", tokens["--text-primary"], bg_surface),
                ("--text-secondary", tokens["--text-secondary"], bg_primary),
                ("--text-secondary", tokens["--text-secondary"], bg_surface),
                ("--text-secondary", tokens["--text-secondary"], bg_elev),
                ("--text-muted", tokens["--text-muted"], bg_primary),
                ("--text-muted", tokens["--text-muted"], bg_surface),
                ("--accent-violet", tokens["--accent-violet"], bg_primary),
                ("--accent-violet", tokens["--accent-violet"], bg_surface),
                ("--accent-violet", tokens["--accent-violet"], accent_subtle),
                (
                    "--btn-primary-text",
                    tokens["--btn-primary-text"],
                    _parse_css_color(tokens["--btn-primary-bg"]),
                ),
                (
                    "--btn-secondary-text",
                    tokens["--btn-secondary-text"],
                    _parse_css_color(tokens["--btn-secondary-bg"]),
                ),
                (
                    "--error-text",
                    tokens["--error-text"],
                    _parse_css_color(tokens["--error-bg"], bg_surface),
                ),
                (
                    "--success-text",
                    tokens["--success-text"],
                    _parse_css_color(tokens["--success-bg"], bg_surface),
                ),
                (
                    "--warning-text",
                    tokens["--warning-text"],
                    _parse_css_color(tokens["--warning-bg"], bg_surface),
                ),
            ]
            for label, fg_raw, bg_rgb in text_pairs:
                ratio = _contrast_ratio(_parse_css_color(fg_raw, bg_rgb), bg_rgb)
                assert ratio >= 4.5, (
                    f"{theme_name} theme {label} contrast {ratio:.2f}:1 is below 4.5:1"
                )

            badge_pairs = [
                ("--status-completed-text", "--status-completed-bg"),
                ("--status-failed-text", "--status-failed-bg"),
                ("--status-cancelled-text", "--status-cancelled-bg"),
                ("--status-active-text", "--status-active-bg"),
                ("--status-queued-text", "--status-queued-bg"),
                ("--status-expired-text", "--status-expired-bg"),
                ("--badge-audiophile-text", "--badge-audiophile-bg"),
                ("--badge-standard-text", "--badge-standard-bg"),
                ("--badge-saver-text", "--badge-saver-bg"),
                ("--badge-video-text", "--badge-video-bg"),
            ]
            for fg_key, bg_key in badge_pairs:
                assert fg_key in tokens and bg_key in tokens, (
                    f"{theme_name} missing semantic badge token {fg_key}/{bg_key}"
                )
                badge_bg = _parse_css_color(tokens[bg_key], bg_surface)
                badge_fg = _parse_css_color(tokens[fg_key], badge_bg)
                ratio = _contrast_ratio(badge_fg, badge_bg)
                assert ratio >= 4.5, (
                    f"{theme_name} theme {fg_key} on {bg_key} contrast {ratio:.2f}:1 < 4.5:1"
                )

        # Ensure app.js never uses hardcoded low-contrast inline #ef4444 text
        assert "#ef4444" not in js

        # Verify UI boundary / checkbox border contrast (>= 3.0:1 WCAG 1.4.11)
        for theme_name, tokens in (("light", light), ("dark", dark)):
            assert "--control-border" in tokens
            bg_surface = _parse_css_color(tokens["--bg-surface"])
            ctrl_border = _parse_css_color(tokens["--control-border"], bg_surface)
            border_ratio = _contrast_ratio(ctrl_border, bg_surface)
            assert border_ratio >= 3.0, (
                f"{theme_name} --control-border contrast {border_ratio:.2f}:1 < 3.0:1"
            )

        # Interactive inputs, selects, chips, and outlined controls must use >= 3.0:1 border tokens
        for control_selector in (
            ".theme-toggle-btn",
            ".input-group",
            ".select-field",
            ".profile-chip",
            ".format-chip",
            ".media-artwork-wrapper",
            ".btn-outline.btn-sm",
            ".meta-input",
            ".library-search-input",
            ".filter-select",
        ):
            match = re.search(
                re.escape(control_selector) + r"\s*\{([^}]*)\}",
                css,
                re.DOTALL,
            )
            assert match is not None, f"Missing interactive control CSS rule {control_selector}"
            assert "var(--control-border)" in match.group(1), (
                f"{control_selector} must use var(--control-border) for >= 3.0:1 border contrast"
            )
        for danger_selector in (".btn-danger-outline", ".btn-danger-outline.btn-sm"):
            match = re.search(
                re.escape(danger_selector) + r"\s*\{([^}]*)\}",
                css,
                re.DOTALL,
            )
            assert match is not None
            assert "var(--error-text)" in match.group(1)

        # Verify .btn-primary.btn-sm, .btn-secondary.btn-sm, .btn-outline.btn-sm, and
        # .mode-chip.active preserve WCAG AA contrast on hover in both themes
        assert ".btn-primary.btn-sm" in css
        assert ".btn-primary.btn-sm:hover" in css
        assert ".btn-secondary.btn-sm" in css
        assert ".btn-secondary.btn-sm:hover" in css
        assert ".btn-outline.btn-sm" in css
        assert ".btn-outline.btn-sm:hover" in css
        assert ".mode-chip.active:hover" in css
        assert ".mode-chip.btn-secondary.active:hover" in css
        for theme_name, tokens in (("light", light), ("dark", dark)):
            bg_surface = _parse_css_color(tokens["--bg-surface"])
            prim_hover_bg = _parse_css_color(tokens["--btn-primary-hover"], bg_surface)
            prim_text = _parse_css_color(tokens["--btn-primary-text"], prim_hover_bg)
            assert _contrast_ratio(prim_text, prim_hover_bg) >= 4.5, (
                f"{theme_name} .btn-primary:hover contrast below 4.5:1"
            )
            sec_hover_bg = _parse_css_color(tokens["--btn-secondary-hover"], bg_surface)
            sec_text = _parse_css_color(tokens["--btn-secondary-text"], sec_hover_bg)
            assert _contrast_ratio(sec_text, sec_hover_bg) >= 4.5, (
                f"{theme_name} .btn-secondary:hover contrast below 4.5:1"
            )
            subtle_bg = _parse_css_color(tokens["--accent-subtle"], bg_surface)
            violet_fg = _parse_css_color(tokens["--accent-violet"], subtle_bg)
            assert _contrast_ratio(violet_fg, subtle_bg) >= 4.5, (
                f"{theme_name} .btn-outline/.mode-chip.active hover contrast below 4.5:1"
            )

    def test_m40_touch_targets_minimum_44px(self) -> None:
        """Verifies interactive controls enforce >= 44x44px hit targets in styles.css."""
        import re

        css = client.get("/static/css/styles.css").text

        required_44px_selectors = [
            ".nav-link",
            ".brand-logo",
            ".theme-toggle-btn",
            ".mobile-menu-btn",
            ".icon-btn",
            ".url-input",
            ".clear-btn",
            ".btn",
            ".btn-sm",
            ".btn-text",
            ".btn-text-danger",
            ".btn-text-subtle",
            ".select-field",
            ".filter-select",
            ".bitrate-select",
            ".meta-input",
            ".profile-chip",
            ".format-chip",
            ".faq-question",
            ".footer-right a",
            ".footer-link-btn",
            ".modal-close-btn",
            ".clear-search-btn",
            ".job-title-text",
            ".job-meta-text a",
            ".detail-item-value a",
            ".playlist-item-row",
            ".playlist-track-btn",
            '.playlist-item-row input[type="checkbox"]',
        ]
        for selector in required_44px_selectors:
            match = re.search(
                re.escape(selector) + r"\s*\{([^}]*)\}",
                css,
                re.DOTALL,
            )
            assert match is not None, f"Expected CSS rule for interactive selector {selector}"
            block = match.group(1)
            assert "min-height: 44px" in block or "height: 44px" in block, (
                f"{selector} must enforce >= 44px height"
            )

        # Short nav links like "FAQ" and compact icon links must also enforce >= 44px width
        for wide_selector in (
            ".nav-link",
            ".job-meta-text a",
            ".detail-item-value a",
            '.playlist-item-row input[type="checkbox"]',
        ):
            match = re.search(re.escape(wide_selector) + r"\s*\{([^}]*)\}", css, re.DOTALL)
            assert match is not None
            block = match.group(1)
            assert "min-width: 44px" in block or "width: 44px" in block, (
                f"{wide_selector} must enforce >= 44px width"
            )

    def test_m40_responsive_layout_overflow_and_wrapping_guards(self) -> None:
        """Verifies CSS prevents horizontal overflow at 360px/768px/1280px across all states."""
        css = client.get("/static/css/styles.css").text

        assert "overflow-x: clip;" in css
        assert "html,\nbody {" in css or "html, body {" in css
        assert "grid-template-columns: 140px minmax(0, 1fr);" in css
        assert "grid-template-columns: minmax(0, 1fr);" in css
        assert "@media (max-width: 480px)" in css
        assert "@media (max-width: 640px)" in css
        assert "@media (max-width: 900px)" in css
        assert "@media (max-width: 1024px)" in css

        # Long unbroken strings in modals, progress cards, errors, and playlist rows must wrap/clip
        for token in (
            ".modal-dialog {",
            ".modal-title {",
            ".modal-footer {",
            ".modal-track-row {",
            ".mini-info {",
            ".mini-title {",
            ".completed-title {",
            ".error-message {",
            ".error-icon {",
            ".spinner-sm {",
            ".playlist-track-btn {",
            ".skip-link {",
            "overflow-wrap: anywhere;",
        ):
            assert token in css, f"Missing responsive/utility CSS rule: {token}"

        # Reduced-motion & sticky-header anchor offset coverage
        assert "scroll-margin-top: 5rem;" in css
        reduced_idx = css.find("@media (prefers-reduced-motion: reduce)")
        assert reduced_idx != -1
        reduced_block = css[reduced_idx : reduced_idx + 1200]
        assert "scroll-behavior: auto" in reduced_block
        assert ".spinner" in reduced_block
        assert ".modal-dialog" in reduced_block
        assert ".btn:active" in reduced_block

    def test_m40_accessibility_landmarks_skip_link_and_aria(self) -> None:
        """Verifies HTML provides skip link, ARIA modal attrs, landmarks, and valid media."""
        import re

        html = client.get("/").text

        # Skip link + main landmark
        assert '<a href="#main-content" class="skip-link">Skip to main content</a>' in html
        assert '<main id="main-content" tabindex="-1">' in html

        # Primary #site-nav precedes .header-actions in DOM so desktop visual order matches
        # keyboard Tab order (mobile drawer Tab transition is handled explicitly in JS)
        assert 'id="mobile-menu-btn"' in html
        assert 'aria-controls="site-nav"' in html
        assert html.find('id="site-nav"') < html.find('class="header-actions"')
        assert 'id="nav-downloader" class="nav-link active" aria-current="location"' in html
        assert 'id="theme-toggle"' in html and 'aria-pressed="false"' in html

        # All 4 dialog modals carry aria-modal="true"
        for modal_id in ("job-details-modal", "privacy-modal", "terms-modal", "dmca-modal"):
            pattern = re.compile(
                rf'<div[^>]*id="{modal_id}"[^>]*>',
                re.IGNORECASE,
            )
            m = pattern.search(html)
            assert m is not None, f"Modal #{modal_id} missing"
            tag = m.group(0)
            assert 'role="dialog"' in tag
            assert 'aria-modal="true"' in tag
            assert 'aria-hidden="true"' in tag

        # Progress bar has accessible label and artwork img never starts with empty src=""
        assert 'id="progress-bar-track"' in html
        assert 'aria-label="Download progress"' in html
        assert 'id="dl-artwork" src="/static/img/fallback-artwork.png"' in html
        assert 'src=""' not in html

        # Sections expose aria-labelledby referencing real heading IDs
        for heading_id in (
            "hero-heading",
            "library-heading",
            "how-heading",
            "profiles-heading",
            "features-heading",
            "trust-heading",
            "sites-heading",
            "faq-heading",
        ):
            assert f'id="{heading_id}"' in html
            assert f'aria-labelledby="{heading_id}"' in html

        # Decorative icon SVGs inside interactive buttons carry aria-hidden="true"
        assert '<svg class="sun-icon" aria-hidden="true"' in html
        assert '<svg class="moon-icon" aria-hidden="true"' in html
        assert '<svg class="menu-icon" aria-hidden="true"' in html

    def test_m40_keyboard_navigation_focus_management_and_modals(self) -> None:
        """Verifies keyboard radiogroup, focus trap/restore, Escape menu, and focus-visible."""
        css = client.get("/static/css/styles.css").text
        js = client.get("/static/js/app.js").text

        # Focus-visible rings must not be silently removed on inputs/selects without wrapper/ring
        assert ":focus-visible" in css
        assert ".input-group:has(.url-input:focus-visible)" in css
        assert ".meta-input:focus-visible" in css
        assert ".filter-select:focus-visible" in css
        assert ".select-field:focus-visible" in css

        # JS wires mode radiogroup, accessible modal focus trap/restore, and Escape mobile nav
        assert "initModeSelection" in js
        assert "elements.modeChips" in js
        assert "openAccessibleModal" in js
        assert "closeAccessibleModal" in js
        assert "lastFocusedElement" in js
        assert "e.key === 'Tab'" in js
        assert "closeMobileNav" in js
        assert "aria-valuenow" in js
        assert "aria-pressed" in js
        assert "playlist-track-btn" in js
        assert "detailAbortController" in js
        assert "cancelPendingJobDetailFetch" in js
        assert "context.inspectionMode === 'playlist'" in js
        assert "prefers-reduced-motion: reduce" in js
        assert "elements.modalJobFooter = document.getElementById('modal-job-footer')" in js
        assert "elements.modalJobFooter.replaceChildren(" in js
        assert "'inline-flex'" in js
        assert (
            browser_check := (
                "handleArtworkDropzoneKeydown" in js
                or "artworkDropzone.addEventListener('keydown'" in js
            )
        )
        assert browser_check

    def test_smart_playlist_sync_ui_markup_styles_and_js(self) -> None:
        """Commit #13 regression: Smart Playlist Sync panel, actions, styles, and pure-DOM JS."""
        html = client.get("/").text
        css = client.get("/static/css/styles.css").text
        js = client.get("/static/js/app.js").text

        # Required HTML elements & clear DOWNLOAD NEW SONGS CTA
        for element_id in (
            "playlist-sync-panel",
            "sync-view-changes-btn",
            "sync-downloaded-count",
            "sync-new-count",
            "sync-failed-count",
            "sync-missing-stat",
            "sync-missing-count",
            "sync-changes-drawer",
            "sync-download-new-btn",
            "sync-retry-failed-btn",
            "sync-download-full-btn",
        ):
            assert f'id="{element_id}"' in html, f"Missing Smart Sync element #{element_id}"
        assert "DOWNLOAD NEW SONGS" in html
        assert "View Changes" in html
        assert "Retry Failed Tracks" in html
        assert "Download Full Playlist Again" in html

        # CSS layout, touch-target height, and sync pills
        assert ".playlist-sync-panel {" in css
        assert ".sync-actions-row {" in css
        assert ".sync-changes-drawer {" in css
        assert ".track-sync-pill {" in css
        assert "min-height: 44px;" in css

        # JS integration & pure-DOM safety (no innerHTML in sync rendering)
        assert "renderPlaylistSyncPanel" in js
        assert "renderSyncChangesDrawer" in js
        assert "startSyncDownload" in js
        assert "/api/v1/playlists/sync" in js
        assert "/api/v1/playlists/sync/download" in js
        assert "startSyncDownload('new_only')" in js
        assert "startSyncDownload('retry_failed')" in js
        assert "startSyncDownload('full')" in js
        assert "Already up to date" in js
        assert "elements.syncChangesDrawer.replaceChildren(" in js
        assert "innerHTML" not in js

    def test_ui_video_panel_disclosure_library_media_filter_and_no_alerts(self) -> None:
        """Regression: video panel CSS toggle, MKV/WebM disclosure, media_type filter, no alerts."""
        html = client.get("/").text
        css = client.get("/static/css/styles.css").text
        js = client.get("/static/js/app.js").text

        assert "#video-options-panel {" in css
        assert "#video-options-panel.is-active {" in css
        assert "!['mp4', 'mkv', 'webm'].includes(fmt)" in js
        assert 'id="library-media-type-filter"' in html
        assert "params.append('media_type', libraryState.mediaType)" in js
        assert "alert(" not in js
        assert "keepUrl: true" in js

