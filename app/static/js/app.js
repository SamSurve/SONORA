/**
 * SONORA — Modern Music Downloader Application Controller
 *
 * Implements state machine UI transitions, API communication,
 * Server-Sent Events (SSE) real-time streaming, playlist selection,
 * theme management, and startup animation lifecycle.
 */

(function () {
  'use strict';

  // State Enums
  const States = {
    IDLE: 'state-idle',
    INSPECTING: 'state-inspecting',
    READY: 'state-ready',
    DOWNLOADING: 'state-downloading',
    COMPLETED: 'state-completed',
    FAILED: 'state-failed',
    CANCELLED: 'state-cancelled',
  };

  // Application State Context
  const context = {
    currentState: States.IDLE,
    inspectionMode: 'auto',
    selectedProfile: 'standard',
    targetFormat: 'mp3_320',
    quality: '320',
    metadata: null,
    customArtwork: null,
    activePlaylistTrackIndex: 1,
    playlistTrackOverrides: {},
    selectedTrackIndices: [],
    currentJobId: null,
    eventSource: null,
    ssePollInterval: null,
    inspectAbortController: null,
    isInspecting: false,
    isSubmittingJob: false,
  };

  const modalState = {
    activeModal: null,
    lastFocusedElement: null,
    detailRequestGeneration: 0,
    detailAbortController: null,
  };

  // DOM Elements Registry
  const elements = {};

  function initElements() {
    elements.overlay = document.getElementById('startup-overlay');
    elements.themeToggle = document.getElementById('theme-toggle');
    elements.mobileMenuBtn = document.getElementById('mobile-menu-btn');
    elements.siteNav = document.getElementById('site-nav');
    elements.navLinks = document.querySelectorAll('.site-nav .nav-link');

    elements.urlInput = document.getElementById('url-input');
    elements.clearBtn = document.getElementById('clear-btn');
    elements.submitBtn = document.getElementById('submit-btn');
    elements.cancelInspectingBtn = document.getElementById('cancel-inspecting-btn');
    elements.downloadForm = document.getElementById('download-form');
    elements.modeChips = document.querySelectorAll('.mode-chip');
    elements.profileChips = document.querySelectorAll('.profile-chip');
    elements.profileNote = document.getElementById('profile-note');
    elements.formatChips = document.querySelectorAll('.format-chip');
    elements.bitrateSelect = document.getElementById('bitrate-select');
    elements.qualityNote = document.getElementById('quality-note');

    elements.readyArtwork = document.getElementById('ready-artwork');
    elements.readyBadge = document.getElementById('ready-type-badge');
    elements.readyDuration = document.getElementById('ready-duration');
    elements.readySourceQuality = document.getElementById('ready-source-quality');
    elements.readyConversionWarning = document.getElementById('ready-conversion-warning');
    elements.metaTitle = document.getElementById('meta-title');
    elements.metaArtist = document.getElementById('meta-artist');
    elements.metaAlbum = document.getElementById('meta-album');
    elements.metaYear = document.getElementById('meta-year');
    elements.revertMetaBtn = document.getElementById('revert-meta-btn');
    elements.artworkDropzone = document.getElementById('artwork-dropzone');
    elements.artworkDropOverlay = document.getElementById('artwork-drop-overlay');
    elements.artworkFileInput = document.getElementById('artwork-file-input');
    elements.uploadArtworkBtn = document.getElementById('upload-artwork-btn');
    elements.resetArtworkBtn = document.getElementById('reset-artwork-btn');
    elements.startDownloadBtn = document.getElementById('start-download-btn');
    elements.cancelInspectBtn = document.getElementById('cancel-inspect-btn');

    elements.playlistContainer = document.getElementById('playlist-checklist-container');
    elements.selectedCount = document.getElementById('selected-count');
    elements.totalCount = document.getElementById('total-count');
    elements.selectAllBtn = document.getElementById('select-all-btn');
    elements.playlistList = document.getElementById('playlist-items-list');

    elements.dlArtwork = document.getElementById('dl-artwork');
    elements.dlTitle = document.getElementById('dl-title');
    elements.dlStatusText = document.getElementById('dl-status-text');
    elements.progressBarTrack = document.getElementById('progress-bar-track');
    elements.progressBarFill = document.getElementById('progress-bar-fill');
    elements.progressPercent = document.getElementById('progress-percent');
    elements.dlSpeed = document.getElementById('dl-speed');
    elements.dlEta = document.getElementById('dl-eta');
    elements.cancelDownloadBtn = document.getElementById('cancel-download-btn');

    elements.completedTitle = document.getElementById('completed-title');
    elements.completedMeta = document.getElementById('completed-meta');
    elements.fileDownloadLink = document.getElementById('file-download-link');
    elements.resetBtn = document.getElementById('reset-btn');

    elements.errorMessage = document.getElementById('error-message');
    elements.errorRetryBtn = document.getElementById('error-retry-btn');
    elements.cancelledResetBtn = document.getElementById('cancelled-reset-btn');

    // Library & History elements
    elements.librarySearch = document.getElementById('library-search');
    elements.libraryClearSearch = document.getElementById('library-clear-search');
    elements.libraryStatusFilter = document.getElementById('library-status-filter');
    elements.libraryProfileFilter = document.getElementById('library-profile-filter');
    elements.libraryRefreshBtn = document.getElementById('library-refresh-btn');
    elements.libraryClearFinishedBtn = document.getElementById('library-clear-finished-btn');
    elements.libraryFeedback = document.getElementById('library-feedback');
    elements.libraryTable = document.getElementById('library-table');
    elements.libraryTbody = document.getElementById('library-tbody');
    elements.libraryLoading = document.getElementById('library-loading');
    elements.libraryEmpty = document.getElementById('library-empty');
    elements.paginationInfo = document.getElementById('pagination-info');
    elements.paginationPrev = document.getElementById('pagination-prev');
    elements.paginationNext = document.getElementById('pagination-next');
    elements.paginationCurrent = document.getElementById('pagination-current');
    elements.jobDetailsModal = document.getElementById('job-details-modal');
    elements.modalJobTitle = document.getElementById('modal-job-title');
    elements.modalJobBody = document.getElementById('modal-job-body');
    elements.modalJobFooter = document.getElementById('modal-job-footer');
    elements.modalCloseBtn = document.getElementById('modal-close-btn');
    elements.modalDismissBtn = document.getElementById('modal-dismiss-btn');
  }

  // State Machine Switcher
  function setState(targetState) {
    context.currentState = targetState;
    Object.values(States).forEach((stateId) => {
      const el = document.getElementById(stateId);
      if (el) {
        if (stateId === targetState) {
          el.classList.add('active');
        } else {
          el.classList.remove('active');
        }
      }
    });
  }

  // Theme Controller
  function initTheme() {
    const savedTheme = localStorage.getItem('sonora-theme') || 'light';
    document.documentElement.setAttribute('data-theme', savedTheme);
    if (elements.themeToggle) {
      elements.themeToggle.setAttribute('aria-pressed', savedTheme === 'dark' ? 'true' : 'false');
    }

    elements.themeToggle.addEventListener('click', () => {
      const current = document.documentElement.getAttribute('data-theme');
      const next = current === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', next);
      elements.themeToggle.setAttribute('aria-pressed', next === 'dark' ? 'true' : 'false');
      localStorage.setItem('sonora-theme', next);
    });
  }

  // Startup Animation Controller
  function initStartupAnimation() {
    const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const duration = prefersReducedMotion ? 100 : 1000;

    setTimeout(() => {
      if (elements.overlay) {
        elements.overlay.classList.add('fade-out');
        setTimeout(() => {
          elements.overlay.style.display = 'none';
        }, 400);
      }
    }, duration);
  }

  // Download Profile Selection Panel Handler
  const profileNotes = {
    audiophile: 'Lossless FLAC extraction preserving original source acoustic quality.',
    standard: 'Universal compatibility MP3 transcode at 320 kbps CBR.',
    space_saver: 'Lightweight and efficient M4A/AAC audio transcode at 128 kbps.',
    raw_video: 'Preserves full video and audio stream in an MP4 container.',
  };

  function setChipGroupSelection(chips, activeChip) {
    if (!chips || chips.length === 0) return;
    chips.forEach((c) => {
      c.classList.remove('active');
      c.setAttribute('aria-checked', 'false');
      c.setAttribute('tabindex', '-1');
    });
    if (activeChip) {
      activeChip.classList.add('active');
      activeChip.setAttribute('aria-checked', 'true');
      activeChip.setAttribute('tabindex', '0');
    } else if (chips[0]) {
      chips[0].setAttribute('tabindex', '0');
    }
  }

  function findChipByAttr(chips, attrName, attrValue) {
    if (!chips) return null;
    return Array.from(chips).find((c) => c.getAttribute(attrName) === attrValue) || null;
  }

  function populateBitrateOptions(format, activeQuality) {
    if (!elements.bitrateSelect) return;
    const fmt = String(format || 'mp3_320').toLowerCase();
    let options = [];
    let isDisabled = false;

    if (fmt.startsWith('mp3')) {
      options = [
        { value: '320', label: '320 kbps CBR' },
        { value: '256', label: '256 kbps CBR' },
        { value: '192', label: '192 kbps CBR' },
        { value: '128', label: '128 kbps CBR' },
        { value: 'v0', label: 'VBR V0 (~245 kbps)' },
      ];
    } else if (fmt === 'm4a') {
      options = [
        { value: 'best', label: 'Direct Stream Copy (Native AAC)' },
        { value: '320', label: '320 kbps AAC' },
        { value: '256', label: '256 kbps AAC' },
        { value: '192', label: '192 kbps AAC' },
        { value: '128', label: '128 kbps AAC' },
      ];
    } else if (fmt === 'opus') {
      options = [
        { value: 'best', label: 'Direct Stream Copy (Native Opus)' },
        { value: '320', label: '320 kbps Opus' },
        { value: '256', label: '256 kbps Opus' },
        { value: '192', label: '192 kbps Opus' },
        { value: '128', label: '128 kbps Opus' },
      ];
    } else if (fmt === 'ogg' || fmt === 'aac') {
      const tag = fmt.toUpperCase();
      options = [
        { value: '320', label: `320 kbps ${tag}` },
        { value: '256', label: `256 kbps ${tag}` },
        { value: '192', label: `192 kbps ${tag}` },
        { value: '128', label: `128 kbps ${tag}` },
        { value: 'best', label: `Source Default ${tag}` },
      ];
    } else if (fmt === 'flac' || fmt === 'wav') {
      options = [
        {
          value: 'lossless',
          label: fmt === 'flac' ? 'Lossless Container (FLAC)' : 'Uncompressed PCM (WAV)',
        },
      ];
      isDisabled = true;
    } else if (fmt === 'mp4') {
      options = [{ value: 'best', label: 'Original Stream Copy (MP4)' }];
      isDisabled = true;
    }

    elements.bitrateSelect.replaceChildren();
    options.forEach((opt) => {
      const el = document.createElement('option');
      el.value = opt.value;
      el.textContent = opt.label;
      if (String(opt.value) === String(activeQuality)) {
        el.selected = true;
      }
      elements.bitrateSelect.appendChild(el);
    });
    elements.bitrateSelect.disabled = isDisabled;
  }

  function isNativeCodecCompatible(targetFmt, sourceCodec) {
    const fmt = String(targetFmt || '').toLowerCase();
    const src = String(sourceCodec || '').toLowerCase();
    if (!src) return true;
    if (fmt === 'opus' || fmt === 'native_opus') {
      return src.includes('opus');
    }
    if (fmt === 'm4a' || fmt === 'native_m4a') {
      return src.includes('aac') || src.includes('mp4a');
    }
    return true;
  }

  function updateQualityNoteForFormat(format, profile) {
    if (!elements.qualityNote) return;
    const srcCodec = context.metadata?.source_audio_codec || '';
    if (profile === 'space_saver') {
      elements.qualityNote.textContent =
        'Space Saver profile: transcodes audio to compact M4A/AAC at 128 kbps.';
    } else if (profile === 'raw_video' || format === 'mp4') {
      elements.qualityNote.textContent =
        'Raw Video profile: preserves full MP4 video and audio streams without audio extraction.';
    } else if (
      (format === 'm4a' || format === 'opus' || (format && format.startsWith('native_'))) &&
      (!context.quality || context.quality === 'best' || context.quality === 'native')
    ) {
      if (!isNativeCodecCompatible(format, srcCodec)) {
        elements.qualityNote.textContent =
          `Source audio is ${srcCodec.toUpperCase()}, so ${format.toUpperCase()} requires lossy re-encoding.`;
      } else {
        elements.qualityNote.textContent =
          'Direct Stream Copy preserves raw source audio without re-encoding loss.';
      }
    } else if (format === 'flac' || format === 'wav') {
      elements.qualityNote.textContent =
        `Encapsulates decoded source audio into ${format.toUpperCase()} without restoring lost frequencies.`;
    } else if (format === 'ogg') {
      elements.qualityNote.textContent =
        `Transcodes audio to OGG Vorbis (${context.quality || '192'} kbps) for open player support.`;
    } else if (format === 'aac') {
      elements.qualityNote.textContent =
        `Transcodes audio to standalone AAC ADTS (${context.quality || '256'} kbps).`;
    } else {
      elements.qualityNote.textContent =
        'Transcodes audio to selected lossy bitrate without enhancing source acoustic detail.';
    }
  }

  function syncFormatChipForProfile(profile) {
    const profileToFormat = {
      audiophile: { format: 'flac', quality: 'lossless', formatChip: 'flac' },
      standard: { format: 'mp3_320', quality: '320', formatChip: 'mp3_320' },
      space_saver: { format: 'm4a', quality: '128', formatChip: 'm4a' },
      raw_video: { format: 'mp4', quality: 'best', formatChip: null },
    };
    const mapping = profileToFormat[profile] || profileToFormat.standard;
    context.targetFormat = mapping.format;
    context.quality = mapping.quality;

    const matchingFormatChip = mapping.formatChip
      ? findChipByAttr(elements.formatChips, 'data-format', mapping.formatChip)
      : null;
    setChipGroupSelection(elements.formatChips, matchingFormatChip);
    populateBitrateOptions(context.targetFormat, context.quality);
    updateQualityNoteForFormat(context.targetFormat, profile);
  }

  function updateReadyQualityDisclosure() {
    if (elements.readySourceQuality && context.metadata) {
      elements.readySourceQuality.textContent =
        context.metadata.source_quality_note ||
        'Source stream metadata not reported before download.';
    }

    if (!elements.readyConversionWarning) return;
    if (!context.metadata) {
      elements.readyConversionWarning.style.display = 'none';
      elements.readyConversionWarning.textContent = '';
      return;
    }

    const fmt = String(context.targetFormat || 'mp3_320').toLowerCase();
    let q = String(context.quality || '').toLowerCase();
    if (!q && fmt.startsWith('mp3_')) {
      q = fmt.slice(4) === 'vbr' ? 'v0' : fmt.slice(4);
    }
    const srcCodec = String(context.metadata.source_audio_codec || '').toLowerCase();
    const srcBitrate = Number(context.metadata.source_audio_bitrate_kbps || 0);
    const isSourceLossless = context.metadata.is_source_lossless === true;
    let warningText = '';

    if ((fmt === 'flac' || fmt === 'wav') && !isSourceLossless) {
      const srcDesc = srcBitrate
        ? `~${Math.round(srcBitrate)} kbps ${srcCodec || 'lossy'}`
        : srcCodec || 'lossy streamed';
      warningText =
        `Lossy-to-${fmt.toUpperCase()} notice: encapsulates ${srcDesc} source audio ` +
        'into a lossless container without restoring discarded frequencies.';
    } else if (
      (fmt === 'opus' || fmt === 'native_opus' || fmt === 'm4a' || fmt === 'native_m4a') &&
      (!q || q === 'best' || q === 'native') &&
      srcCodec &&
      !isNativeCodecCompatible(fmt, srcCodec)
    ) {
      const targetLabel = fmt.replace('native_', '').toUpperCase();
      warningText =
        `Source audio is ${srcCodec.toUpperCase()}, so converting to ${targetLabel} ` +
        'requires lossy re-encoding instead of direct stream copy.';
    } else if (fmt !== 'mp4' && srcBitrate > 0) {
      const targetNum = q === 'v0' ? 245 : parseInt(q, 10) || 0;
      if (targetNum > srcBitrate + 8) {
        const targetLabel = q === 'v0' ? 'VBR V0 (~245 kbps)' : `${targetNum} kbps`;
        warningText =
          `Acoustic honesty notice: target bitrate (${targetLabel}) exceeds ` +
          `source (~${Math.round(srcBitrate)} kbps); re-encoding cannot increase detail.`;
      }
    }

    if (warningText) {
      elements.readyConversionWarning.textContent = warningText;
      elements.readyConversionWarning.style.display = 'block';
    } else {
      elements.readyConversionWarning.textContent = '';
      elements.readyConversionWarning.style.display = 'none';
    }
  }

  function selectProfileChip(chip) {
    if (!elements.profileChips) return;
    setChipGroupSelection(elements.profileChips, chip);

    const profile = chip.getAttribute('data-profile') || 'standard';
    context.selectedProfile = profile;
    syncFormatChipForProfile(profile);
    updateReadyQualityDisclosure();

    if (elements.profileNote && profileNotes[profile]) {
      elements.profileNote.textContent = profileNotes[profile];
    }
  }

  function initRadioGroupNavigation(chips, onSelect) {
    if (!chips || chips.length === 0) return;
    const chipList = Array.from(chips);
    chipList.forEach((chip, index) => {
      chip.addEventListener('click', () => {
        onSelect(chip);
      });

      chip.addEventListener('keydown', (e) => {
        let nextIndex = null;
        if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
          e.preventDefault();
          nextIndex = (index + 1) % chipList.length;
        } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
          e.preventDefault();
          nextIndex = (index - 1 + chipList.length) % chipList.length;
        } else if (e.key === 'Home') {
          e.preventDefault();
          nextIndex = 0;
        } else if (e.key === 'End') {
          e.preventDefault();
          nextIndex = chipList.length - 1;
        } else if (e.key === ' ' || e.key === 'Enter') {
          e.preventDefault();
          onSelect(chip);
          return;
        }
        if (nextIndex !== null) {
          chipList[nextIndex].focus();
          onSelect(chipList[nextIndex]);
        }
      });
    });
  }

  function selectModeChip(chip) {
    if (!elements.modeChips || !chip) return;
    setChipGroupSelection(elements.modeChips, chip);
    context.inspectionMode = chip.getAttribute('data-mode') || 'auto';
  }

  function initModeSelection() {
    initRadioGroupNavigation(elements.modeChips, selectModeChip);
  }

  function initProfileSelection() {
    initRadioGroupNavigation(elements.profileChips, selectProfileChip);
  }

  // Format & Quality Selection Panel Handler (MED-07 Keyboard & Radio Semantics)
  function selectFormatChip(chip) {
    setChipGroupSelection(elements.formatChips, chip);

    context.targetFormat = chip.getAttribute('data-format');
    context.quality = chip.getAttribute('data-quality');

    if (context.targetFormat === 'mp3_320') {
      const standardChip = findChipByAttr(elements.profileChips, 'data-profile', 'standard');
      setChipGroupSelection(elements.profileChips, standardChip);
      context.selectedProfile = 'standard';
      if (elements.profileNote) {
        elements.profileNote.textContent = profileNotes.standard;
      }
    } else if (context.targetFormat === 'flac') {
      const audiophileChip = findChipByAttr(elements.profileChips, 'data-profile', 'audiophile');
      setChipGroupSelection(elements.profileChips, audiophileChip);
      context.selectedProfile = 'audiophile';
      if (elements.profileNote) {
        elements.profileNote.textContent = profileNotes.audiophile;
      }
    } else {
      setChipGroupSelection(elements.profileChips, null);
      context.selectedProfile = null;
      if (elements.profileNote) {
        elements.profileNote.textContent =
          'Custom audio format selected — preset profile override cleared.';
      }
    }

    populateBitrateOptions(context.targetFormat, context.quality);
    updateQualityNoteForFormat(context.targetFormat, context.selectedProfile);
    updateReadyQualityDisclosure();
  }

  function initBitrateSelection() {
    if (!elements.bitrateSelect) return;
    populateBitrateOptions(context.targetFormat, context.quality);
    elements.bitrateSelect.addEventListener('change', () => {
      const selectedBitrate = elements.bitrateSelect.value;
      context.quality = selectedBitrate;

      if (context.targetFormat && context.targetFormat.startsWith('mp3')) {
        context.targetFormat =
          selectedBitrate === 'v0' ? 'mp3_vbr' : `mp3_${selectedBitrate}`;
        const mp3Chip =
          findChipByAttr(elements.formatChips, 'data-format', context.targetFormat) ||
          findChipByAttr(elements.formatChips, 'data-format', 'mp3_320');
        setChipGroupSelection(elements.formatChips, mp3Chip);

        if (selectedBitrate === '320') {
          const stdChip = findChipByAttr(elements.profileChips, 'data-profile', 'standard');
          setChipGroupSelection(elements.profileChips, stdChip);
          context.selectedProfile = 'standard';
          if (elements.profileNote) elements.profileNote.textContent = profileNotes.standard;
        } else {
          setChipGroupSelection(elements.profileChips, null);
          context.selectedProfile = null;
          if (elements.profileNote) {
            elements.profileNote.textContent =
              'Custom audio bitrate selected — preset profile override cleared.';
          }
        }
      } else if (context.targetFormat === 'm4a' && selectedBitrate === '128') {
        const saverChip = findChipByAttr(elements.profileChips, 'data-profile', 'space_saver');
        setChipGroupSelection(elements.profileChips, saverChip);
        context.selectedProfile = 'space_saver';
        if (elements.profileNote) elements.profileNote.textContent = profileNotes.space_saver;
      } else {
        setChipGroupSelection(elements.profileChips, null);
        context.selectedProfile = null;
        if (elements.profileNote) {
          elements.profileNote.textContent =
            'Custom audio bitrate selected — preset profile override cleared.';
        }
      }

      updateQualityNoteForFormat(context.targetFormat, context.selectedProfile);
      updateReadyQualityDisclosure();
    });
  }

  function initFormatSelection() {
    initRadioGroupNavigation(elements.formatChips, selectFormatChip);
  }

  // URL Input Handlers
  function initInputHandlers() {
    elements.clearBtn.addEventListener('click', () => {
      elements.urlInput.value = '';
      elements.urlInput.focus();
    });

    elements.downloadForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const url = elements.urlInput.value.trim();
      if (!url) return;
      await handleMetadataInspection(url);
    });
  }

  // Metadata Inspection Action with Bounded Timeout & AbortController (CRIT-07, HIGH-06)
  async function handleMetadataInspection(url) {
    if (context.isInspecting) return;
    context.isInspecting = true;

    // Guard UI against double submission
    if (elements.submitBtn) {
      elements.submitBtn.disabled = true;
      elements.submitBtn.textContent = 'Inspecting...';
    }
    if (elements.urlInput) {
      elements.urlInput.disabled = true;
    }

    const controller = new AbortController();
    context.inspectAbortController = controller;

    // 15-second bounded inspection timeout
    const timeoutId = setTimeout(() => {
      controller.abort('timeout');
    }, 15000);

    setState(States.INSPECTING);

    try {
      const response = await fetch('/api/v1/metadata', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url, is_playlist: context.inspectionMode === 'playlist' }),
        signal: controller.signal,
      });

      clearTimeout(timeoutId);

      const json = await response.json();
      if (!response.ok) {
        const errorMsg = json.detail?.message || 'Failed to inspect link metadata.';
        showError(errorMsg);
        return;
      }

      context.metadata = json.data;
      renderReadyState();
      setState(States.READY);
    } catch (err) {
      clearTimeout(timeoutId);
      if (err.name === 'AbortError' || controller.signal.aborted) {
        if (controller.signal.reason === 'user_cancelled') {
          resetToIdle();
          return;
        }
        showError('Metadata inspection timed out after 15 seconds. Please verify the URL and try again.');
      } else {
        showError('Network error connecting to SONORA backend service.');
      }
    } finally {
      clearTimeout(timeoutId);
      context.isInspecting = false;
      context.inspectAbortController = null;
      if (elements.submitBtn) {
        elements.submitBtn.disabled = false;
        elements.submitBtn.textContent = 'Inspect';
      }
      if (elements.urlInput) {
        elements.urlInput.disabled = false;
      }
    }
  }

  const FALLBACK_ARTWORK_SVG =
    'data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" width="160" height="160" ' +
    'viewBox="0 0 24 24" fill="%231E1E1E" stroke="%236366F1" stroke-width="1.5">' +
    '<rect width="20" height="20" x="2" y="2" rx="3" fill="%23262626"/>' +
    '<circle cx="12" cy="12" r="4" stroke="%23818CF8"/>' +
    '<circle cx="12" cy="12" r="1.5" fill="%23818CF8"/></svg>';

  // Render Metadata Ready View & Populate Editor
  function renderReadyState() {
    const data = context.metadata;
    if (!data) return;

    context.customArtwork = null;
    context.activePlaylistTrackIndex = 1;
    context.playlistTrackOverrides = {};

    if (elements.resetArtworkBtn) {
      elements.resetArtworkBtn.style.display = 'none';
    }

    // Populate editor fields
    if (elements.metaTitle) {
      elements.metaTitle.value = data.title || '';
    }
    if (elements.metaArtist) {
      elements.metaArtist.value = data.uploader || '';
    }
    if (elements.metaAlbum) {
      elements.metaAlbum.value = data.is_playlist ? data.title || '' : '';
    }
    if (elements.metaYear) {
      elements.metaYear.value = '';
    }

    if (elements.readyDuration) {
      elements.readyDuration.textContent = formatDuration(data.duration_seconds || 0);
    }

    updateReadyQualityDisclosure();

    if (data.thumbnail_url) {
      elements.readyArtwork.src = data.thumbnail_url;
      elements.dlArtwork.src = data.thumbnail_url;
    } else {
      elements.readyArtwork.src = FALLBACK_ARTWORK_SVG;
      elements.dlArtwork.src = FALLBACK_ARTWORK_SVG;
    }

    elements.readyArtwork.onerror = function () {
      this.src = FALLBACK_ARTWORK_SVG;
    };
    elements.dlArtwork.onerror = function () {
      this.src = FALLBACK_ARTWORK_SVG;
    };

    if (data.is_playlist && data.tracks && data.tracks.length > 0) {
      elements.readyBadge.textContent = `Playlist (${data.tracks.length} tracks)`;
      elements.playlistContainer.style.display = 'block';
      renderPlaylistItems(data.tracks);
    } else {
      elements.readyBadge.textContent = 'Single Track';
      elements.playlistContainer.style.display = 'none';
      context.selectedTrackIndices = [1];
      if (elements.startDownloadBtn) {
        elements.startDownloadBtn.disabled = false;
        elements.startDownloadBtn.title = '';
      }
    }
  }

  // Playlist Checklist Renderer & Track Focus Switcher
  function renderPlaylistItems(tracks) {
    elements.playlistList.replaceChildren();
    context.selectedTrackIndices = tracks.map((t) => t.index);

    elements.totalCount.textContent = tracks.length;
    elements.selectedCount.textContent = tracks.length;

    if (elements.startDownloadBtn) {
      elements.startDownloadBtn.disabled = tracks.length === 0;
      elements.startDownloadBtn.title =
        tracks.length === 0 ? 'Select at least one track to download' : '';
    }

    tracks.forEach((track) => {
      const item = document.createElement('div');
      item.className = 'playlist-item-row';
      item.setAttribute('data-track-index', String(track.index));
      const isActive = track.index === context.activePlaylistTrackIndex;
      if (isActive) {
        item.classList.add('selected-active');
      }

      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.className = 'track-checkbox';
      checkbox.setAttribute('data-index', String(track.index));
      checkbox.setAttribute(
        'aria-label',
        `Select track ${track.index}: ${track.title || 'Untitled Track'}`
      );
      checkbox.checked = true;

      const trackBtn = document.createElement('button');
      trackBtn.type = 'button';
      trackBtn.className = 'playlist-track-btn';
      trackBtn.setAttribute('aria-pressed', isActive ? 'true' : 'false');

      const trackNum = document.createElement('span');
      trackNum.className = 'track-num';
      trackNum.textContent = `${String(track.index).padStart(2, '0')}.`;

      const trackName = document.createElement('span');
      trackName.className = 'track-name';
      trackName.textContent = track.title || 'Untitled Track';

      const trackDur = document.createElement('span');
      trackDur.className = 'track-dur';
      trackDur.textContent = formatDuration(track.duration_seconds);

      trackBtn.appendChild(trackNum);
      trackBtn.appendChild(trackName);
      trackBtn.appendChild(trackDur);

      item.appendChild(checkbox);
      item.appendChild(trackBtn);

      checkbox.addEventListener('change', () => {
        updateSelectedTrackIndices();
      });

      // Clicking or pressing Enter/Space on track button switches editor focus without toggling checkbox
      trackBtn.addEventListener('click', () => {
        switchActivePlaylistTrack(track.index);
      });

      elements.playlistList.appendChild(item);
    });

    elements.selectAllBtn.onclick = () => {
      const checkboxes = elements.playlistList.querySelectorAll('.track-checkbox');
      const allChecked = Array.from(checkboxes).every((cb) => cb.checked);
      checkboxes.forEach((cb) => (cb.checked = !allChecked));
      updateSelectedTrackIndices();
    };
  }

  function switchActivePlaylistTrack(trackIndex) {
    if (!context.metadata || !context.metadata.tracks) return;
    context.activePlaylistTrackIndex = trackIndex;

    // Highlight row and sync aria-pressed on track button
    const rows = elements.playlistList.querySelectorAll('.playlist-item-row');
    rows.forEach((r) => {
      const isSelected = r.getAttribute('data-track-index') === String(trackIndex);
      r.classList.toggle('selected-active', isSelected);
      const trackBtn = r.querySelector('.playlist-track-btn');
      if (trackBtn) {
        trackBtn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
      }
    });

    const track = context.metadata.tracks.find((t) => t.index === trackIndex);
    if (!track) return;

    const override = context.playlistTrackOverrides[trackIndex] || {};
    if (elements.metaTitle) {
      elements.metaTitle.value = override.title !== undefined ? override.title : track.title;
    }
    if (elements.metaArtist) {
      elements.metaArtist.value =
        override.artist !== undefined ? override.artist : context.metadata.uploader || '';
    }
  }

  function updateSelectedTrackIndices() {
    const checkboxes = elements.playlistList.querySelectorAll('.track-checkbox');
    const selected = [];
    checkboxes.forEach((cb) => {
      if (cb.checked) {
        selected.push(parseInt(cb.getAttribute('data-index'), 10));
      }
    });
    context.selectedTrackIndices = selected;
    elements.selectedCount.textContent = selected.length;

    // Disable download button when no tracks are selected
    if (elements.startDownloadBtn) {
      if (selected.length === 0) {
        elements.startDownloadBtn.disabled = true;
        elements.startDownloadBtn.title = 'Select at least one track to download';
      } else {
        elements.startDownloadBtn.disabled = false;
        elements.startDownloadBtn.title = '';
      }
    }
  }

  // Artwork Dropzone & File Upload Controller
  function initArtworkHandlers() {
    [elements.readyArtwork, elements.dlArtwork].forEach((imgEl) => {
      if (imgEl) {
        imgEl.addEventListener('error', () => {
          if (imgEl.src !== FALLBACK_ARTWORK_SVG) {
            imgEl.src = FALLBACK_ARTWORK_SVG;
          }
        });
      }
    });

    if (!elements.artworkFileInput || !elements.uploadArtworkBtn) return;

    elements.uploadArtworkBtn.addEventListener('click', () => {
      elements.artworkFileInput.click();
    });

    if (elements.artworkDropzone) {
      elements.artworkDropzone.addEventListener('click', (e) => {
        if (e.target !== elements.resetArtworkBtn) {
          elements.artworkFileInput.click();
        }
      });

      elements.artworkDropzone.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          elements.artworkFileInput.click();
        }
      });

      ['dragenter', 'dragover'].forEach((eventName) => {
        elements.artworkDropzone.addEventListener(eventName, (e) => {
          e.preventDefault();
          e.stopPropagation();
          elements.artworkDropzone.classList.add('drag-over');
        });
      });

      ['dragleave', 'drop'].forEach((eventName) => {
        elements.artworkDropzone.addEventListener(eventName, (e) => {
          e.preventDefault();
          e.stopPropagation();
          elements.artworkDropzone.classList.remove('drag-over');
        });
      });

      elements.artworkDropzone.addEventListener('drop', (e) => {
        const dt = e.dataTransfer;
        if (dt && dt.files && dt.files.length > 0) {
          handleArtworkFile(dt.files[0]);
        }
      });
    }

    elements.artworkFileInput.addEventListener('change', () => {
      if (elements.artworkFileInput.files && elements.artworkFileInput.files.length > 0) {
        handleArtworkFile(elements.artworkFileInput.files[0]);
      }
    });

    if (elements.resetArtworkBtn) {
      elements.resetArtworkBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        restoreOriginalArtwork();
      });
    }
  }

  function handleArtworkFile(file) {
    const validMimes = ['image/jpeg', 'image/png', 'image/webp'];
    if (!validMimes.includes(file.type)) {
      alert('Unsupported image format. Please select a JPEG, PNG, or WEBP image.');
      return;
    }

    // 10 MB limit
    if (file.size > 10 * 1024 * 1024) {
      alert('Artwork image exceeds 10 MB maximum size limit.');
      return;
    }

    const reader = new FileReader();
    reader.onload = function (e) {
      const dataUrl = e.target.result;
      context.customArtwork = dataUrl;
      elements.readyArtwork.src = dataUrl;
      elements.dlArtwork.src = dataUrl;
      if (elements.resetArtworkBtn) {
        elements.resetArtworkBtn.style.display = 'inline-flex';
      }
    };
    reader.readAsDataURL(file);
  }

  function restoreOriginalArtwork() {
    context.customArtwork = null;
    if (elements.artworkFileInput) {
      elements.artworkFileInput.value = '';
    }
    if (elements.resetArtworkBtn) {
      elements.resetArtworkBtn.style.display = 'none';
    }
    const orig = context.metadata?.thumbnail_url || FALLBACK_ARTWORK_SVG;
    elements.readyArtwork.src = orig;
    elements.dlArtwork.src = orig;
  }

  // Metadata Input Change & Revert Controller
  function initMetadataEditorHandlers() {
    if (elements.revertMetaBtn) {
      elements.revertMetaBtn.addEventListener('click', () => {
        if (!context.metadata) return;
        if (elements.metaTitle) {
          elements.metaTitle.value = context.metadata.title || '';
        }
        if (elements.metaArtist) {
          elements.metaArtist.value = context.metadata.uploader || '';
        }
        if (elements.metaAlbum) {
          elements.metaAlbum.value = context.metadata.is_playlist ? context.metadata.title || '' : '';
        }
        if (elements.metaYear) {
          elements.metaYear.value = '';
        }
        restoreOriginalArtwork();
        context.playlistTrackOverrides = {};
      });
    }

    // Dynamic field synchronization for playlist tracks
    const syncPlaylistFields = () => {
      if (!context.metadata || !context.metadata.is_playlist) return;
      const tIdx = context.activePlaylistTrackIndex;
      if (!context.playlistTrackOverrides[tIdx]) {
        context.playlistTrackOverrides[tIdx] = {};
      }
      if (elements.metaTitle) {
        context.playlistTrackOverrides[tIdx].title = elements.metaTitle.value.trim();
        // Update track title in checklist row DOM
        const row = elements.playlistList.querySelector(`[data-track-index="${tIdx}"] .track-name`);
        if (row) {
          row.textContent = elements.metaTitle.value.trim() || 'Untitled Track';
        }
      }
      if (elements.metaArtist) {
        context.playlistTrackOverrides[tIdx].artist = elements.metaArtist.value.trim();
      }
    };

    if (elements.metaTitle) {
      elements.metaTitle.addEventListener('input', syncPlaylistFields);
    }
    if (elements.metaArtist) {
      elements.metaArtist.addEventListener('input', syncPlaylistFields);
    }
  }

  // Start Download Action with Metadata & Artwork Overrides
  async function startDownload() {
    if (!context.metadata || context.isSubmittingJob) return;

    if (
      context.metadata.is_playlist &&
      (!context.selectedTrackIndices || context.selectedTrackIndices.length === 0)
    ) {
      showError('Please select at least one track from the playlist to download.');
      return;
    }

    context.isSubmittingJob = true;

    if (elements.startDownloadBtn) {
      elements.startDownloadBtn.disabled = true;
      elements.startDownloadBtn.textContent = 'Enqueuing...';
    }

    setState(States.DOWNLOADING);

    const overrides = {};
    const titleVal = elements.metaTitle ? elements.metaTitle.value.trim() : '';
    const artistVal = elements.metaArtist ? elements.metaArtist.value.trim() : '';
    const albumVal = elements.metaAlbum ? elements.metaAlbum.value.trim() : '';
    const yearVal = elements.metaYear ? elements.metaYear.value.trim() : '';

    if (titleVal) overrides.title = titleVal;
    if (artistVal) overrides.artist = artistVal;
    if (albumVal) overrides.album = albumVal;
    if (yearVal) {
      const parsedYear = parseInt(yearVal, 10);
      if (!isNaN(parsedYear) && parsedYear >= 1000 && parsedYear <= 2100) {
        overrides.year = parsedYear;
      }
    }
    if (context.customArtwork) {
      overrides.artwork = context.customArtwork;
    }

    const displayTitle = overrides.title || context.metadata.title;
    elements.dlTitle.textContent = displayTitle;
    elements.dlStatusText.textContent = 'Enqueuing job...';
    elements.progressBarFill.style.width = '0%';
    elements.progressPercent.textContent = '0%';
    if (elements.progressBarTrack) {
      elements.progressBarTrack.setAttribute('aria-valuenow', '0');
    }

    try {
      const payload = {
        url: context.metadata.url,
        format: context.targetFormat,
        quality: context.quality,
        profile: context.selectedProfile,
        is_playlist: context.metadata.is_playlist,
        selected_indices: context.selectedTrackIndices,
        title: displayTitle,
        metadata_overrides: Object.keys(overrides).length > 0 ? overrides : null,
        track_overrides:
          Object.keys(context.playlistTrackOverrides).length > 0
            ? context.playlistTrackOverrides
            : null,
      };

      const response = await fetch('/api/v1/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });

      const json = await response.json();
      if (!response.ok) {
        const msg = json.detail?.message || 'Failed to submit download job.';
        showError(msg);
        return;
      }

      context.currentJobId = json.data.job_id;
      connectSSE(context.currentJobId);
    } catch (err) {
      showError('Failed to initiate job submission.');
    } finally {
      context.isSubmittingJob = false;
      if (elements.startDownloadBtn) {
        elements.startDownloadBtn.disabled = false;
        elements.startDownloadBtn.textContent = 'Confirm & Download';
      }
    }
  }

  // Real-Time SSE Listener
  function connectSSE(jobId) {
    if (context.eventSource) {
      context.eventSource.close();
    }

    const sseUrl = `/api/v1/jobs/${jobId}/events`;
    context.eventSource = new EventSource(sseUrl);

    context.eventSource.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        updateProgressUI(data);

        if (data.status === 'completed') {
          closeSSE();
          renderCompletedState(data);
        } else if (data.status === 'failed') {
          closeSSE();
          showError(data.error_message || 'Download task failed.');
        } else if (data.status === 'cancelled') {
          closeSSE();
          setState(States.CANCELLED);
        }
      } catch (e) {
        console.error('Error parsing SSE event:', e);
      }
    };

    context.eventSource.onerror = () => {
      console.warn('SSE connection interrupted, falling back to polling...');
      closeSSE();
      startPollingFallback(jobId);
    };
  }

  // Maximum retry parameters for SSE polling fallback (CRIT-02)
  const MAX_POLL_FAILURES = 5;
  const MAX_POLL_404_RETRIES = 2;
  const MAX_POLL_ATTEMPTS = 180; // 6 minutes maximum polling duration
  const POLL_INTERVAL_MS = 2000;

  function startPollingFallback(jobId) {
    if (context.ssePollInterval) {
      clearInterval(context.ssePollInterval);
      context.ssePollInterval = null;
    }

    let consecutiveErrors = 0;
    let consecutive404s = 0;
    let pollAttempts = 0;

    context.ssePollInterval = setInterval(async () => {
      pollAttempts += 1;
      if (pollAttempts > MAX_POLL_ATTEMPTS) {
        closeSSE();
        showError('Download monitoring timed out. Please verify the download or retry.');
        return;
      }

      try {
        const res = await fetch(`/api/v1/jobs/${jobId}`);
        const json = await res.json();
        if (res.ok && json.data) {
          // Reset error counters on successful status response
          consecutiveErrors = 0;
          consecutive404s = 0;

          const data = json.data;
          updateProgressUI(data);

          if (data.status === 'completed') {
            closeSSE();
            renderCompletedState(data);
          } else if (data.status === 'failed') {
            closeSSE();
            showError(data.error_message || 'Download task failed.');
          } else if (data.status === 'cancelled') {
            closeSSE();
            setState(States.CANCELLED);
          }
        } else if (res.status === 404) {
          consecutive404s += 1;
          if (consecutive404s >= MAX_POLL_404_RETRIES) {
            closeSSE();
            showError('Download job was not found or has expired. Please try again.');
          }
        } else {
          consecutiveErrors += 1;
          if (consecutiveErrors >= MAX_POLL_FAILURES) {
            closeSSE();
            showError('Server error while checking download progress. Please try again later.');
          }
        }
      } catch (err) {
        console.error('Polling error:', err);
        consecutiveErrors += 1;
        if (consecutiveErrors >= MAX_POLL_FAILURES) {
          closeSSE();
          showError('Lost network connection to server. Please check your connection.');
        }
      }
    }, POLL_INTERVAL_MS);
  }

  function closeSSE() {
    if (context.eventSource) {
      context.eventSource.close();
      context.eventSource = null;
    }
    if (context.ssePollInterval) {
      clearInterval(context.ssePollInterval);
      context.ssePollInterval = null;
    }
  }

  function updateProgressUI(data) {
    const progress = Math.min(100, Math.max(0, data.progress || 0));
    const roundedProgress = Math.round(progress);
    elements.progressBarFill.style.width = `${progress}%`;
    elements.progressPercent.textContent = `${roundedProgress}%`;
    if (elements.progressBarTrack) {
      elements.progressBarTrack.setAttribute('aria-valuenow', String(roundedProgress));
    }

    if (data.current_title) {
      elements.dlTitle.textContent = data.current_title;
    }

    elements.dlStatusText.textContent = `Status: ${data.status || 'downloading'}`;

    if (data.speed) {
      const mbps = (data.speed / (1024 * 1024)).toFixed(1);
      elements.dlSpeed.textContent = `${mbps} MB/s`;
    }

    if (data.eta !== undefined) {
      elements.dlEta.textContent = `ETA: ${data.eta}s`;
    }
  }

  // Cancel Download Handler
  async function cancelDownload() {
    if (!context.currentJobId) return;

    if (elements.cancelDownloadBtn) {
      elements.cancelDownloadBtn.disabled = true;
      elements.cancelDownloadBtn.textContent = 'Cancelling...';
    }

    try {
      const response = await fetch(`/api/v1/jobs/${context.currentJobId}/cancel`, {
        method: 'POST',
      });
      let json = null;
      try {
        json = await response.json();
      } catch (_parseErr) {
        json = null;
      }

      if (!response.ok) {
        const msg =
          json?.detail?.message || `Failed to cancel download (HTTP ${response.status}).`;
        if (response.status === 404) {
          closeSSE();
          showError(msg);
        } else if (elements.dlStatusText) {
          elements.dlStatusText.textContent = msg;
        } else {
          showError(msg);
        }
        return;
      }

      closeSSE();
      setState(States.CANCELLED);
    } catch (err) {
      console.error('Cancellation error:', err);
      if (elements.dlStatusText) {
        elements.dlStatusText.textContent =
          'Network error while cancelling download. Please try again.';
      }
    } finally {
      if (elements.cancelDownloadBtn) {
        elements.cancelDownloadBtn.disabled = false;
        elements.cancelDownloadBtn.textContent = 'Cancel Download';
      }
    }
  }

  // Render Completed State
  function renderCompletedState(data) {
    setState(States.COMPLETED);
    elements.completedTitle.textContent =
      data.title || data.current_title || context.metadata?.title || 'Completed Audio File';
    elements.completedMeta.textContent = `Format: ${context.targetFormat.toUpperCase()} • Status: Ready`;

    const downloadUrl = sanitizeDownloadPath(
      `/api/v1/downloads/${encodeURIComponent(context.currentJobId || '')}/file`
    );
    if (downloadUrl) {
      elements.fileDownloadLink.href = downloadUrl;
    } else {
      elements.fileDownloadLink.removeAttribute('href');
    }
  }

  // Error Helper
  function showError(msg) {
    setState(States.FAILED);
    elements.errorMessage.textContent = msg || 'An unexpected error occurred.';
  }

  // Reset to Idle
  function resetToIdle() {
    closeSSE();
    if (context.inspectAbortController) {
      context.inspectAbortController.abort('user_cancelled');
      context.inspectAbortController = null;
    }
    context.metadata = null;
    context.currentJobId = null;
    context.isInspecting = false;
    context.isSubmittingJob = false;
    restoreOriginalArtwork();
    context.playlistTrackOverrides = {};
    context.activePlaylistTrackIndex = 1;

    if (elements.metaTitle) elements.metaTitle.value = '';
    if (elements.metaArtist) elements.metaArtist.value = '';
    if (elements.metaAlbum) elements.metaAlbum.value = '';
    if (elements.metaYear) elements.metaYear.value = '';

    if (elements.submitBtn) {
      elements.submitBtn.disabled = false;
      elements.submitBtn.textContent = 'Inspect';
    }
    if (elements.urlInput) {
      elements.urlInput.disabled = false;
      elements.urlInput.value = '';
    }
    if (elements.startDownloadBtn) {
      elements.startDownloadBtn.disabled = false;
      elements.startDownloadBtn.textContent = 'Confirm & Download';
    }

    setState(States.IDLE);
  }

  // Helper Formatter
  function formatDuration(sec) {
    const s = parseInt(sec, 10) || 0;
    const hours = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const secs = s % 60;
    if (hours > 0) {
      return `${hours}:${mins < 10 ? '0' : ''}${mins}:${secs < 10 ? '0' : ''}${secs}`;
    }
    return `${mins}:${secs < 10 ? '0' : ''}${secs}`;
  }

  // Event Listeners Binding
  function bindActionListeners() {
    elements.cancelInspectBtn.addEventListener('click', resetToIdle);
    if (elements.cancelInspectingBtn) {
      elements.cancelInspectingBtn.addEventListener('click', () => {
        if (context.inspectAbortController) {
          context.inspectAbortController.abort('user_cancelled');
        }
        resetToIdle();
      });
    }
    elements.startDownloadBtn.addEventListener('click', startDownload);
    elements.cancelDownloadBtn.addEventListener('click', cancelDownload);
    elements.resetBtn.addEventListener('click', resetToIdle);
    elements.errorRetryBtn.addEventListener('click', resetToIdle);
    elements.cancelledResetBtn.addEventListener('click', resetToIdle);
  }

  function closeMobileNav(returnFocus = false) {
    if (!elements.siteNav || !elements.siteNav.classList.contains('open')) return;
    elements.siteNav.classList.remove('open');
    if (elements.mobileMenuBtn) {
      elements.mobileMenuBtn.setAttribute('aria-expanded', 'false');
      const menuIcon = elements.mobileMenuBtn.querySelector('.menu-icon');
      const closeIcon = elements.mobileMenuBtn.querySelector('.close-icon');
      if (menuIcon && closeIcon) {
        menuIcon.style.display = 'block';
        closeIcon.style.display = 'none';
      }
      if (returnFocus) {
        elements.mobileMenuBtn.focus();
      }
    }
  }

  // Navigation & Mobile Drawer Controller
  function initNavigation() {
    if (elements.mobileMenuBtn && elements.siteNav) {
      elements.mobileMenuBtn.addEventListener('click', () => {
        const isOpen = elements.siteNav.classList.toggle('open');
        elements.mobileMenuBtn.setAttribute('aria-expanded', String(isOpen));
        const menuIcon = elements.mobileMenuBtn.querySelector('.menu-icon');
        const closeIcon = elements.mobileMenuBtn.querySelector('.close-icon');
        if (menuIcon && closeIcon) {
          menuIcon.style.display = isOpen ? 'none' : 'block';
          closeIcon.style.display = isOpen ? 'block' : 'none';
        }
      });

      elements.mobileMenuBtn.addEventListener('keydown', (e) => {
        if (
          e.key === 'Tab' &&
          !e.shiftKey &&
          elements.siteNav.classList.contains('open') &&
          elements.navLinks &&
          elements.navLinks.length > 0
        ) {
          e.preventDefault();
          elements.navLinks[0].focus();
        }
      });

      document.addEventListener('click', (e) => {
        if (
          elements.siteNav.classList.contains('open') &&
          !elements.siteNav.contains(e.target) &&
          !elements.mobileMenuBtn.contains(e.target)
        ) {
          closeMobileNav(false);
        }
      });
    }

    if (elements.navLinks && elements.navLinks.length > 0) {
      const firstNavLink = elements.navLinks[0];
      const lastNavLink = elements.navLinks[elements.navLinks.length - 1];
      firstNavLink.addEventListener('keydown', (e) => {
        if (
          e.key === 'Tab' &&
          e.shiftKey &&
          elements.siteNav &&
          elements.siteNav.classList.contains('open') &&
          elements.mobileMenuBtn
        ) {
          e.preventDefault();
          elements.mobileMenuBtn.focus();
        }
      });
      lastNavLink.addEventListener('keydown', (e) => {
        if (
          e.key === 'Tab' &&
          !e.shiftKey &&
          elements.siteNav &&
          elements.siteNav.classList.contains('open')
        ) {
          closeMobileNav(false);
        }
      });
    }

    elements.navLinks.forEach((link) => {
      link.addEventListener('click', () => {
        elements.navLinks.forEach((l) => {
          l.classList.remove('active');
          l.removeAttribute('aria-current');
        });
        link.classList.add('active');
        link.setAttribute('aria-current', 'location');
        closeMobileNav(false);
      });
    });

    // Scrollspy for active nav link highlighting
    const sections = document.querySelectorAll('section[id]');
    window.addEventListener('scroll', () => {
      const scrollY = window.pageYOffset;
      sections.forEach((section) => {
        const sectionHeight = section.offsetHeight;
        const sectionTop = section.offsetTop - 120;
        const sectionId = section.getAttribute('id');
        if (scrollY > sectionTop && scrollY <= sectionTop + sectionHeight) {
          elements.navLinks.forEach((l) => {
            if (l.getAttribute('href') === `#${sectionId}`) {
              l.classList.add('active');
              l.setAttribute('aria-current', 'location');
            } else {
              l.classList.remove('active');
              l.removeAttribute('aria-current');
            }
          });
        }
      });
    });
  }

  // =========================================================================
  // UTILITIES & DEBOUNCE CONTROLLER (UI-01)
  // =========================================================================

  function debounce(func, waitMs = 250) {
    let timeoutId = null;
    const debounced = function (...args) {
      clearTimeout(timeoutId);
      timeoutId = setTimeout(() => {
        timeoutId = null;
        func.apply(this, args);
      }, waitMs);
    };
    debounced.cancel = function () {
      if (timeoutId !== null) {
        clearTimeout(timeoutId);
        timeoutId = null;
      }
    };
    return debounced;
  }

  // =========================================================================
  // LIBRARY & HISTORY CONTROLLER
  // =========================================================================

  const libraryState = {
    page: 1,
    pageSize: 15,
    status: '',
    profile: '',
    searchQuery: '',
    totalItems: 0,
    totalPages: 1,
    isLoading: false,
    searchGeneration: 0,
    activeAbortController: null,
    debouncedSearch: null,
  };

  function sanitizeExternalUrl(rawUrl) {
    if (typeof rawUrl !== 'string') return null;
    const trimmed = rawUrl.trim();
    if (!trimmed) return null;
    try {
      const parsed = new URL(trimmed);
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        return parsed.href;
      }
    } catch (_err) {
      return null;
    }
    return null;
  }

  function sanitizeDownloadPath(rawUrl) {
    if (typeof rawUrl !== 'string') return null;
    const trimmed = rawUrl.trim();
    if (
      !trimmed ||
      trimmed.startsWith('//') ||
      trimmed.includes('\\') ||
      /[\x00-\x1f\x7f]/.test(trimmed) ||
      !trimmed.startsWith('/api/')
    ) {
      return null;
    }
    try {
      const sentinelOrigin = 'https://sonora-origin.invalid';
      const parsed = new URL(trimmed, sentinelOrigin);
      if (parsed.origin !== sentinelOrigin || !parsed.pathname.startsWith('/api/')) {
        return null;
      }
      const decodedPath = decodeURIComponent(parsed.pathname);
      if (
        !decodedPath.startsWith('/api/') ||
        decodedPath.includes('\\') ||
        /(?:^|\/)\.\.?(?:\/|$)/.test(decodedPath)
      ) {
        return null;
      }
      return `${parsed.pathname}${parsed.search}${parsed.hash}`;
    } catch (_err) {
      return null;
    }
  }

  function normalizeStatusToken(status, fallback = 'queued') {
    if (typeof status !== 'string') return fallback;
    const cleaned = status.trim().toLowerCase().replace(/[^a-z0-9_-]/g, '');
    return cleaned || fallback;
  }

  function showLibraryFeedback(message, isError = false) {
    if (!elements.libraryFeedback) return;
    if (!message) {
      elements.libraryFeedback.textContent = '';
      elements.libraryFeedback.classList.remove('is-error');
      elements.libraryFeedback.style.display = 'none';
      return;
    }
    elements.libraryFeedback.textContent = message;
    elements.libraryFeedback.classList.toggle('is-error', Boolean(isError));
    elements.libraryFeedback.style.display = 'block';
  }

  async function fetchLibraryJobs() {
    if (!elements.libraryTbody) return;

    // 1. Abort previous in-flight library search request
    if (libraryState.activeAbortController) {
      libraryState.activeAbortController.abort('superseded');
      libraryState.activeAbortController = null;
    }

    // 2. Increment request generation guard & create new AbortController
    const currentGeneration = ++libraryState.searchGeneration;
    const controller = new AbortController();
    libraryState.activeAbortController = controller;

    libraryState.isLoading = true;
    if (elements.libraryLoading) elements.libraryLoading.style.display = 'flex';
    if (elements.libraryEmpty) elements.libraryEmpty.style.display = 'none';

    try {
      const params = new URLSearchParams({
        page: String(libraryState.page),
        page_size: String(libraryState.pageSize),
      });

      if (libraryState.status) params.append('status', libraryState.status);
      if (libraryState.profile) params.append('profile', libraryState.profile);
      if (libraryState.searchQuery) params.append('q', libraryState.searchQuery);

      const res = await fetch(`/api/v1/jobs?${params.toString()}`, {
        signal: controller.signal,
      });

      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = await res.json();

      // 3. Stale response guard: Ignore out-of-order responses from superseded requests
      if (currentGeneration !== libraryState.searchGeneration) return;

      const data = json.data || {};
      const items = data.items || [];
      const pagination = data.pagination || {};

      const totalPages = pagination.total_pages || 1;
      if (items.length === 0 && (pagination.total_items || 0) > 0 && libraryState.page > totalPages) {
        libraryState.page = totalPages;
        return fetchLibraryJobs();
      }

      libraryState.totalItems = pagination.total_items || 0;
      libraryState.totalPages = totalPages;

      renderLibraryTable(items);
      updateLibraryPagination(pagination);
    } catch (err) {
      // 4. Silently ignore intentional abort cancellations without showing error UI
      if (err.name === 'AbortError' || controller.signal.aborted) {
        return;
      }

      console.error('Failed to fetch library jobs:', err);
      // Only render error UI if this is still the active generation
      if (currentGeneration === libraryState.searchGeneration && elements.libraryTbody) {
        const errRow = document.createElement('tr');
        const errCell = document.createElement('td');
        errCell.colSpan = 6;
        errCell.className = 'text-center library-error-cell';
        errCell.textContent = 'Failed to load library history. Please try refreshing.';
        errRow.appendChild(errCell);
        elements.libraryTbody.replaceChildren(errRow);
      }
    } finally {
      // 5. Cleanup loading state only for the active generation
      if (currentGeneration === libraryState.searchGeneration) {
        libraryState.isLoading = false;
        libraryState.activeAbortController = null;
        if (elements.libraryLoading) elements.libraryLoading.style.display = 'none';
      }
    }
  }

  function renderLibraryTable(items) {
    if (!elements.libraryTbody) return;
    elements.libraryTbody.replaceChildren();

    if (items.length === 0) {
      if (elements.libraryEmpty) elements.libraryEmpty.style.display = 'flex';
      return;
    }

    if (elements.libraryEmpty) elements.libraryEmpty.style.display = 'none';

    const activeStatuses = ['queued', 'fetching_metadata', 'downloading', 'converting', 'tagging'];

    items.forEach((job) => {
      const tr = document.createElement('tr');

      const jobId = typeof job.id === 'string' ? job.id : String(job.id || '');
      const title = job.title || 'Untitled Audio';
      const shortId = jobId.substring(0, 8);
      const isPlaylist = Boolean(job.is_playlist);
      const trackCount = job.track_count || (isPlaylist ? 'Multiple' : 1);
      const formattedDate = job.created_at
        ? new Date(job.created_at).toLocaleDateString(undefined, {
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
          })
        : '—';

      const statusText = job.status || 'queued';
      const statusBadgeClass = `status-${normalizeStatusToken(statusText, 'queued')}`;
      const safeSourceUrl = sanitizeExternalUrl(job.url);
      const safeDownloadUrl = job.file_available ? sanitizeDownloadPath(job.download_url) : null;

      // Column 1: Title & Metadata
      const tdTitle = document.createElement('td');
      const titleCell = document.createElement('div');
      titleCell.className = 'job-title-cell';

      const titleLink = document.createElement('a');
      titleLink.href = '#';
      titleLink.className = 'job-title-text view-details-btn';
      titleLink.setAttribute('data-id', jobId);
      titleLink.title = title;
      titleLink.textContent = title;
      titleLink.addEventListener('click', (e) => {
        e.preventDefault();
        if (jobId) showJobDetailsModal(jobId);
      });

      const metaSpan = document.createElement('span');
      metaSpan.className = 'job-meta-text';
      metaSpan.appendChild(document.createTextNode(`ID: ${shortId} • `));
      if (safeSourceUrl) {
        const srcLink = document.createElement('a');
        srcLink.href = safeSourceUrl;
        srcLink.target = '_blank';
        srcLink.rel = 'noopener noreferrer';
        srcLink.style.color = 'inherit';
        srcLink.style.textDecoration = 'underline';
        srcLink.textContent = 'Source';
        metaSpan.appendChild(srcLink);
      } else {
        const srcInvalid = document.createElement('span');
        srcInvalid.textContent = 'Source';
        srcInvalid.title = 'Invalid or unsupported source URL';
        metaSpan.appendChild(srcInvalid);
      }

      titleCell.appendChild(titleLink);
      titleCell.appendChild(metaSpan);
      tdTitle.appendChild(titleCell);
      tr.appendChild(tdTitle);

      // Column 2: Profile / Format
      const tdProfile = document.createElement('td');
      const profileWrap = document.createElement('div');
      profileWrap.style.display = 'flex';
      profileWrap.style.flexDirection = 'column';
      profileWrap.style.gap = '0.2rem';

      const profileSpan = document.createElement('span');
      profileSpan.style.fontWeight = '600';
      profileSpan.style.textTransform = 'capitalize';
      profileSpan.textContent = job.profile || 'standard';

      const formatSpan = document.createElement('span');
      formatSpan.style.fontSize = '0.75rem';
      formatSpan.style.color = 'var(--text-muted)';
      formatSpan.textContent = (job.format || '').toUpperCase();

      profileWrap.appendChild(profileSpan);
      profileWrap.appendChild(formatSpan);
      tdProfile.appendChild(profileWrap);
      tr.appendChild(tdProfile);

      // Column 3: Status Badge
      const tdStatus = document.createElement('td');
      const statusBadge = document.createElement('span');
      statusBadge.className = `status-badge ${statusBadgeClass}`;
      statusBadge.textContent = statusText;
      tdStatus.appendChild(statusBadge);
      tr.appendChild(tdStatus);

      // Column 4: Tracks
      const tdTracks = document.createElement('td');
      const tracksSpan = document.createElement('span');
      tracksSpan.style.fontSize = '0.85rem';
      tracksSpan.textContent = isPlaylist ? `${trackCount} tracks` : '1 track';
      tdTracks.appendChild(tracksSpan);
      tr.appendChild(tdTracks);

      // Column 5: Created Date
      const tdDate = document.createElement('td');
      const dateSpan = document.createElement('span');
      dateSpan.style.fontSize = '0.8rem';
      dateSpan.style.color = 'var(--text-muted)';
      dateSpan.textContent = formattedDate;
      tdDate.appendChild(dateSpan);
      tr.appendChild(tdDate);

      // Column 6: Actions
      const tdActions = document.createElement('td');
      tdActions.className = 'text-right';
      const actionsWrap = document.createElement('div');
      actionsWrap.className = 'library-actions';

      const detailsBtn = document.createElement('button');
      detailsBtn.type = 'button';
      detailsBtn.className = 'btn btn-secondary btn-sm view-details-btn';
      detailsBtn.setAttribute('data-id', jobId);
      detailsBtn.title = 'View details and tracks';
      detailsBtn.textContent = 'Details';
      detailsBtn.addEventListener('click', (e) => {
        e.preventDefault();
        if (jobId) showJobDetailsModal(jobId);
      });
      actionsWrap.appendChild(detailsBtn);

      if (safeDownloadUrl) {
        const dlAnchor = document.createElement('a');
        dlAnchor.href = safeDownloadUrl;
        dlAnchor.className = 'btn btn-primary btn-sm';
        dlAnchor.setAttribute('download', '');
        dlAnchor.title = 'Download file';
        dlAnchor.textContent = 'Download';
        actionsWrap.appendChild(dlAnchor);
      } else if (job.status === 'completed' && !job.file_available) {
        const purgedBadge = document.createElement('span');
        purgedBadge.className = 'status-badge status-expired';
        purgedBadge.title = 'File was purged from storage by Janitor';
        purgedBadge.textContent = 'Purged';
        actionsWrap.appendChild(purgedBadge);
      }

      if (!activeStatuses.includes(job.status)) {
        const retryBtn = document.createElement('button');
        retryBtn.type = 'button';
        retryBtn.className = 'btn btn-secondary btn-sm retry-job-btn';
        retryBtn.setAttribute('data-id', jobId);
        retryBtn.title = 'Retry job';
        retryBtn.textContent = 'Retry';
        retryBtn.addEventListener('click', () => {
          if (jobId) retryJob(jobId, retryBtn);
        });
        actionsWrap.appendChild(retryBtn);

        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.className = 'btn btn-danger-outline btn-sm delete-job-btn';
        deleteBtn.setAttribute('data-id', jobId);
        deleteBtn.title = 'Delete job and files';
        deleteBtn.textContent = 'Delete';
        deleteBtn.addEventListener('click', () => {
          if (jobId) deleteJob(jobId, deleteBtn);
        });
        actionsWrap.appendChild(deleteBtn);
      }

      tdActions.appendChild(actionsWrap);
      tr.appendChild(tdActions);

      elements.libraryTbody.appendChild(tr);
    });
  }

  function updateLibraryPagination(pagination) {
    if (!elements.paginationInfo) return;

    const total = pagination.total_items || 0;
    const page = pagination.page || 1;
    const pageSize = pagination.page_size || libraryState.pageSize;
    const totalPages = pagination.total_pages || 1;

    const start = total === 0 ? 0 : (page - 1) * pageSize + 1;
    const end = Math.min(page * pageSize, total);

    elements.paginationInfo.textContent = `Showing ${start}–${end} of ${total} items`;
    if (elements.paginationCurrent) {
      elements.paginationCurrent.textContent = `Page ${page} of ${totalPages}`;
    }

    if (elements.paginationPrev) {
      elements.paginationPrev.disabled = !pagination.has_prev;
    }
    if (elements.paginationNext) {
      elements.paginationNext.disabled = !pagination.has_next;
    }
  }

  function createModalDetailItem(label, valueContent, options = {}) {
    const item = document.createElement('div');
    item.className = 'detail-item';
    if (options.gridColumn) {
      item.style.gridColumn = options.gridColumn;
    }

    const labelEl = document.createElement('span');
    labelEl.className = 'detail-item-label';
    labelEl.textContent = label;

    const valueEl = document.createElement('span');
    valueEl.className = 'detail-item-value';
    if (options.fontFamily) valueEl.style.fontFamily = options.fontFamily;
    if (options.fontSize) valueEl.style.fontSize = options.fontSize;
    if (options.textTransform) valueEl.style.textTransform = options.textTransform;

    if (valueContent instanceof Node) {
      valueEl.appendChild(valueContent);
    } else {
      valueEl.textContent = valueContent;
    }

    item.appendChild(labelEl);
    item.appendChild(valueEl);
    return item;
  }

  function getFocusableModalElements(modal) {
    if (!modal) return [];
    const selector = [
      'a[href]',
      'button:not([disabled])',
      'input:not([disabled]):not([type="hidden"])',
      'select:not([disabled])',
      'textarea:not([disabled])',
      '[tabindex]:not([tabindex="-1"])',
    ].join(', ');
    return Array.from(modal.querySelectorAll(selector)).filter((el) => {
      const style = window.getComputedStyle(el);
      return style.display !== 'none' && style.visibility !== 'hidden' && el.offsetParent !== null;
    });
  }

  function openAccessibleModal(modal, preferredFocusEl = null) {
    if (!modal) return;
    if (!modalState.activeModal) {
      const activeEl = document.activeElement;
      if (activeEl instanceof HTMLElement) {
        modalState.lastFocusedElement = activeEl;
      }
    }
    modalState.activeModal = modal;
    modal.classList.add('active');
    modal.setAttribute('aria-hidden', 'false');
    document.body.style.overflow = 'hidden';

    const focusables = getFocusableModalElements(modal);
    const target =
      preferredFocusEl && focusables.includes(preferredFocusEl)
        ? preferredFocusEl
        : focusables[0];
    if (target) {
      target.focus();
    }
  }

  function cancelPendingJobDetailFetch() {
    modalState.detailRequestGeneration += 1;
    if (modalState.detailAbortController) {
      modalState.detailAbortController.abort();
      modalState.detailAbortController = null;
    }
  }

  function closeAccessibleModal(modal) {
    if (!modal) return;
    if (modal === elements.jobDetailsModal) {
      cancelPendingJobDetailFetch();
    }
    modal.classList.remove('active');
    modal.setAttribute('aria-hidden', 'true');
    if (modalState.activeModal === modal) {
      modalState.activeModal = null;
    }
    if (!document.querySelector('.modal-backdrop.active')) {
      document.body.style.overflow = '';
      if (modalState.lastFocusedElement && modalState.lastFocusedElement.isConnected) {
        modalState.lastFocusedElement.focus();
      }
      modalState.lastFocusedElement = null;
    }
  }

  function createModalCloseButton(id = 'modal-dismiss-btn-dyn') {
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.id = id;
    closeBtn.className = 'btn btn-secondary';
    closeBtn.textContent = 'Close';
    closeBtn.addEventListener('click', closeJobDetailsModal);
    return closeBtn;
  }

  async function showJobDetailsModal(jobId) {
    if (!elements.jobDetailsModal || !elements.modalJobBody) return;

    cancelPendingJobDetailFetch();
    const requestGeneration = modalState.detailRequestGeneration;
    const abortController = new AbortController();
    modalState.detailAbortController = abortController;

    openAccessibleModal(elements.jobDetailsModal, elements.modalCloseBtn);
    elements.modalJobTitle.textContent = 'Loading Job Details...';

    if (elements.modalJobFooter) {
      elements.modalJobFooter.replaceChildren(createModalCloseButton());
    }

    const loadingWrap = document.createElement('div');
    loadingWrap.style.padding = '2rem';
    loadingWrap.style.textAlign = 'center';
    const spinner = document.createElement('div');
    spinner.className = 'spinner-sm';
    loadingWrap.appendChild(spinner);
    elements.modalJobBody.replaceChildren(loadingWrap);

    try {
      const res = await fetch(`/api/v1/jobs/${encodeURIComponent(jobId)}`, {
        signal: abortController.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = await res.json();
      if (
        requestGeneration !== modalState.detailRequestGeneration ||
        abortController.signal.aborted ||
        modalState.activeModal !== elements.jobDetailsModal
      ) {
        return;
      }
      const job = json.data;
      if (!job) throw new Error('No job data returned');

      elements.modalJobTitle.textContent = job.title || 'Job Details';

      const tracks = job.tracks || [];
      const modalNodes = [];

      const detailGrid = document.createElement('div');
      detailGrid.className = 'detail-grid';

      detailGrid.appendChild(
        createModalDetailItem('Job ID', job.id || '', {
          fontFamily: 'monospace',
          fontSize: '0.75rem',
        })
      );

      const modalStatusText = job.status || 'queued';
      const modalStatusBadge = document.createElement('span');
      modalStatusBadge.className = `status-badge status-${normalizeStatusToken(modalStatusText, 'queued')}`;
      modalStatusBadge.textContent = modalStatusText;
      detailGrid.appendChild(createModalDetailItem('Status', modalStatusBadge));

      detailGrid.appendChild(
        createModalDetailItem('Profile', job.profile || 'standard', {
          textTransform: 'capitalize',
        })
      );

      detailGrid.appendChild(
        createModalDetailItem('Format / Quality', `${job.format || ''} (${job.quality || ''})`)
      );

      detailGrid.appendChild(
        createModalDetailItem(
          'Created At',
          job.created_at ? new Date(job.created_at).toLocaleString() : '—'
        )
      );

      detailGrid.appendChild(
        createModalDetailItem(
          'Completed At',
          job.completed_at ? new Date(job.completed_at).toLocaleString() : '—'
        )
      );

      const safeSourceUrl = sanitizeExternalUrl(job.url);
      let sourceNode;
      if (safeSourceUrl) {
        const srcAnchor = document.createElement('a');
        srcAnchor.href = safeSourceUrl;
        srcAnchor.target = '_blank';
        srcAnchor.rel = 'noopener noreferrer';
        srcAnchor.style.color = 'var(--accent-violet)';
        srcAnchor.style.textDecoration = 'underline';
        srcAnchor.textContent = job.url || safeSourceUrl;
        sourceNode = srcAnchor;
      } else {
        const srcSpan = document.createElement('span');
        srcSpan.textContent = job.url || '—';
        sourceNode = srcSpan;
      }
      detailGrid.appendChild(
        createModalDetailItem('Source URL', sourceNode, { gridColumn: '1/-1' })
      );

      modalNodes.push(detailGrid);

      if (job.error_message) {
        const errBanner = document.createElement('div');
        errBanner.className = 'modal-error-banner';

        const errLabel = document.createElement('strong');
        errLabel.textContent = 'Error: ';
        errBanner.appendChild(errLabel);
        errBanner.appendChild(document.createTextNode(String(job.error_message)));
        modalNodes.push(errBanner);
      }

      if (tracks.length > 0) {
        const tracksSection = document.createElement('div');
        const tracksHeading = document.createElement('div');
        tracksHeading.style.fontSize = '0.8rem';
        tracksHeading.style.fontWeight = '700';
        tracksHeading.style.marginBottom = '0.4rem';
        tracksHeading.style.color = 'var(--text-secondary)';
        tracksHeading.style.textTransform = 'uppercase';
        tracksHeading.textContent = `Tracks (${tracks.length})`;

        const trackList = document.createElement('div');
        trackList.className = 'modal-tracklist';

        tracks.forEach((t) => {
          const row = document.createElement('div');
          row.className = 'modal-track-row';

          const titleSpan = document.createElement('span');
          titleSpan.textContent = `${t.track_index}. ${t.track_title || ''}`;

          const trackStatusText = t.status || 'pending';
          const trackBadge = document.createElement('span');
          trackBadge.className = `status-badge status-${normalizeStatusToken(trackStatusText, 'pending')}`;
          trackBadge.textContent = trackStatusText;

          row.appendChild(titleSpan);
          row.appendChild(trackBadge);
          trackList.appendChild(row);
        });

        tracksSection.appendChild(tracksHeading);
        tracksSection.appendChild(trackList);
        modalNodes.push(tracksSection);
      }

      elements.modalJobBody.replaceChildren(...modalNodes);

      if (elements.modalJobFooter) {
        elements.modalJobFooter.replaceChildren();
        const safeDownloadUrl = job.file_available ? sanitizeDownloadPath(job.download_url) : null;
        if (safeDownloadUrl) {
          const dlLink = document.createElement('a');
          dlLink.href = safeDownloadUrl;
          dlLink.className = 'btn btn-primary';
          dlLink.setAttribute('download', '');
          dlLink.textContent = 'Download File';
          elements.modalJobFooter.appendChild(dlLink);
        }
        const activeStatuses = ['queued', 'fetching_metadata', 'downloading', 'converting', 'tagging'];
        if (!activeStatuses.includes(job.status)) {
          const deleteBtn = document.createElement('button');
          deleteBtn.type = 'button';
          deleteBtn.id = 'modal-delete-btn';
          deleteBtn.className = 'btn btn-danger-outline';
          deleteBtn.textContent = 'Delete';
          deleteBtn.addEventListener('click', () => {
            deleteJob(job.id, deleteBtn, { closeModal: true });
          });
          elements.modalJobFooter.appendChild(deleteBtn);
        }
        elements.modalJobFooter.appendChild(createModalCloseButton());
      }
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (
        requestGeneration !== modalState.detailRequestGeneration ||
        modalState.activeModal !== elements.jobDetailsModal
      ) {
        return;
      }
      console.error('Failed to load job details:', err);
      elements.modalJobTitle.textContent = 'Job Details Unavailable';
      if (elements.modalJobFooter) {
        elements.modalJobFooter.replaceChildren(createModalCloseButton());
      }
      const modalErr = document.createElement('div');
      modalErr.className = 'modal-error-banner';
      modalErr.textContent = 'Failed to load job details.';
      elements.modalJobBody.replaceChildren(modalErr);
    } finally {
      if (modalState.detailAbortController === abortController) {
        modalState.detailAbortController = null;
      }
    }
  }

  function closeJobDetailsModal() {
    closeAccessibleModal(elements.jobDetailsModal);
  }

  async function retryJob(jobId, btnEl) {
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = 'Retrying...';
    }

    try {
      const res = await fetch(`/api/v1/jobs/${jobId}/retry`, { method: 'POST' });
      const json = await res.json();
      if (!res.ok) {
        alert(json.detail?.message || 'Failed to retry job.');
        return;
      }

      const newJob = json.data;
      if (newJob && newJob.id) {
        // Refresh library table
        fetchLibraryJobs();
        // Switch to downloading state and start SSE for this newly submitted job
        context.currentJobId = newJob.id;
        setState(States.DOWNLOADING);
        elements.dlTitle.textContent = newJob.title || 'Processing Retry Download...';
        if (elements.dlStatusText) {
          elements.dlStatusText.textContent = 'Enqueuing job...';
        }
        elements.progressBarFill.style.width = '0%';
        elements.progressPercent.textContent = '0%';
        if (elements.progressBarTrack) {
          elements.progressBarTrack.setAttribute('aria-valuenow', '0');
        }
        connectSSE(newJob.id);
        const prefersReducedMotion =
          window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        window.scrollTo({ top: 0, behavior: prefersReducedMotion ? 'auto' : 'smooth' });
      }
    } catch (err) {
      console.error('Error retrying job:', err);
      alert('An error occurred while retrying the download job.');
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = 'Retry';
      }
    }
  }

  async function deleteJob(jobId, btnEl, options = {}) {
    if (!jobId) return;
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = 'Deleting...';
    }

    try {
      const res = await fetch(`/api/v1/jobs/${encodeURIComponent(jobId)}`, {
        method: 'DELETE',
      });
      let json = null;
      try {
        json = await res.json();
      } catch (_parseErr) {
        json = null;
      }

      if (!res.ok) {
        const msg = json?.detail?.message || `Failed to delete job (HTTP ${res.status}).`;
        showLibraryFeedback(msg, true);
        if (res.status === 404) {
          await fetchLibraryJobs();
        }
        return;
      }

      const shouldRestoreFocus = Boolean(options.closeModal || btnEl);
      if (options.closeModal) {
        closeJobDetailsModal();
      }
      if (context.currentJobId === jobId && context.currentState !== States.DOWNLOADING) {
        context.currentJobId = null;
      }
      showLibraryFeedback('Deleted job and removed stored files.', false);
      await fetchLibraryJobs();
      if (
        shouldRestoreFocus &&
        (!document.activeElement ||
          document.activeElement === document.body ||
          !document.activeElement.isConnected)
      ) {
        if (elements.libraryFeedback && elements.libraryFeedback.style.display !== 'none') {
          elements.libraryFeedback.focus();
        } else if (elements.librarySearch) {
          elements.librarySearch.focus();
        }
      }
    } catch (err) {
      console.error('Error deleting job:', err);
      showLibraryFeedback('Network error while deleting job. Please try again.', true);
    } finally {
      if (btnEl && btnEl.isConnected) {
        btnEl.disabled = false;
        btnEl.textContent = 'Delete';
      }
    }
  }

  async function clearFinishedJobs() {
    const btnEl = elements.libraryClearFinishedBtn;
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = 'Clearing...';
    }

    try {
      const res = await fetch('/api/v1/jobs', { method: 'DELETE' });
      let json = null;
      try {
        json = await res.json();
      } catch (_parseErr) {
        json = null;
      }

      if (!res.ok) {
        const msg =
          json?.detail?.message || `Failed to clear finished jobs (HTTP ${res.status}).`;
        showLibraryFeedback(msg, true);
        return;
      }

      const data = json?.data || {};
      const deletedCount = Number(data.deleted_count || 0);
      const skippedActive = Number(data.skipped_active_count || 0);
      const failedCount = Number(data.failed_count || 0);

      if (failedCount > 0) {
        showLibraryFeedback(
          `Cleared ${deletedCount} finished job(s); ${failedCount} could not be removed because files are in use.`,
          true
        );
      } else if (deletedCount === 0 && skippedActive > 0) {
        showLibraryFeedback(
          'No finished jobs to clear (active downloads were preserved).',
          false
        );
      } else if (deletedCount === 0) {
        showLibraryFeedback('No finished jobs to clear.', false);
      } else if (skippedActive > 0) {
        showLibraryFeedback(
          `Cleared ${deletedCount} finished job(s) (${skippedActive} active job(s) preserved).`,
          false
        );
      } else {
        showLibraryFeedback(`Cleared ${deletedCount} finished job(s).`, false);
      }

      await fetchLibraryJobs();
    } catch (err) {
      console.error('Error clearing finished jobs:', err);
      showLibraryFeedback('Network error while clearing finished jobs. Please try again.', true);
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = 'Clear Finished';
      }
    }
  }

  function initLibrary() {
    if (!elements.librarySearch) return;

    // Initialize 250ms debounced search handler (UI-01)
    if (libraryState.debouncedSearch) {
      libraryState.debouncedSearch.cancel();
    }

    libraryState.debouncedSearch = debounce((query) => {
      libraryState.searchQuery = query;
      libraryState.page = 1;
      fetchLibraryJobs();
    }, 250);

    // Search input debounced handler
    elements.librarySearch.addEventListener('input', () => {
      const query = elements.librarySearch.value.trim();
      if (elements.libraryClearSearch) {
        elements.libraryClearSearch.style.display = query ? 'inline-flex' : 'none';
      }
      libraryState.debouncedSearch(query);
    });

    if (elements.libraryClearSearch) {
      elements.libraryClearSearch.addEventListener('click', () => {
        elements.librarySearch.value = '';
        elements.libraryClearSearch.style.display = 'none';
        if (libraryState.debouncedSearch) {
          libraryState.debouncedSearch.cancel();
        }
        libraryState.searchQuery = '';
        libraryState.page = 1;
        fetchLibraryJobs();
      });
    }

    // Status filter
    if (elements.libraryStatusFilter) {
      elements.libraryStatusFilter.addEventListener('change', () => {
        if (libraryState.debouncedSearch) libraryState.debouncedSearch.cancel();
        libraryState.status = elements.libraryStatusFilter.value;
        libraryState.page = 1;
        fetchLibraryJobs();
      });
    }

    // Profile filter
    if (elements.libraryProfileFilter) {
      elements.libraryProfileFilter.addEventListener('change', () => {
        if (libraryState.debouncedSearch) libraryState.debouncedSearch.cancel();
        libraryState.profile = elements.libraryProfileFilter.value;
        libraryState.page = 1;
        fetchLibraryJobs();
      });
    }

    // Refresh button
    if (elements.libraryRefreshBtn) {
      elements.libraryRefreshBtn.addEventListener('click', () => {
        if (libraryState.debouncedSearch) libraryState.debouncedSearch.cancel();
        showLibraryFeedback('');
        fetchLibraryJobs();
      });
    }

    // Bulk terminal cleanup button (M35)
    if (elements.libraryClearFinishedBtn) {
      elements.libraryClearFinishedBtn.addEventListener('click', () => {
        if (libraryState.debouncedSearch) libraryState.debouncedSearch.cancel();
        clearFinishedJobs();
      });
    }

    // Pagination handlers
    if (elements.paginationPrev) {
      elements.paginationPrev.addEventListener('click', () => {
        if (libraryState.page > 1) {
          if (libraryState.debouncedSearch) libraryState.debouncedSearch.cancel();
          libraryState.page -= 1;
          fetchLibraryJobs();
        }
      });
    }

    if (elements.paginationNext) {
      elements.paginationNext.addEventListener('click', () => {
        if (libraryState.page < libraryState.totalPages) {
          if (libraryState.debouncedSearch) libraryState.debouncedSearch.cancel();
          libraryState.page += 1;
          fetchLibraryJobs();
        }
      });
    }

    // Modal close listeners
    if (elements.modalCloseBtn) {
      elements.modalCloseBtn.addEventListener('click', closeJobDetailsModal);
    }
    if (elements.modalDismissBtn) {
      elements.modalDismissBtn.addEventListener('click', closeJobDetailsModal);
    }

    // Initial load
    fetchLibraryJobs();
  }

  // =========================================================================
  // LEGAL & TRUST MODALS CONTROLLER
  // =========================================================================

  function initLegalModals() {
    const openPrivacyBtn = document.getElementById('open-privacy-btn');
    if (openPrivacyBtn) {
      openPrivacyBtn.addEventListener('click', () => {
        openAccessibleModal(document.getElementById('privacy-modal'));
      });
    }

    const openTermsBtn = document.getElementById('open-terms-btn');
    if (openTermsBtn) {
      openTermsBtn.addEventListener('click', () => {
        openAccessibleModal(document.getElementById('terms-modal'));
      });
    }

    const openDmcaBtn = document.getElementById('open-dmca-btn');
    if (openDmcaBtn) {
      openDmcaBtn.addEventListener('click', () => {
        openAccessibleModal(document.getElementById('dmca-modal'));
      });
    }

    // Generic data-close handler
    document.querySelectorAll('[data-close]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const modalId = btn.getAttribute('data-close');
        if (modalId) {
          closeAccessibleModal(document.getElementById(modalId));
        }
      });
    });

    // Close on backdrop click for all modals
    document.querySelectorAll('.modal-backdrop').forEach((modal) => {
      modal.addEventListener('click', (e) => {
        if (e.target === modal) {
          closeAccessibleModal(modal);
        }
      });
    });

    // Keyboard Trap (Tab / Shift+Tab) & Escape dismissal for modals and mobile nav
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        const activeModals = document.querySelectorAll('.modal-backdrop.active');
        if (activeModals.length > 0) {
          activeModals.forEach((modal) => closeAccessibleModal(modal));
          return;
        }
        if (elements.siteNav && elements.siteNav.classList.contains('open')) {
          closeMobileNav(true);
        }
        return;
      }

      if (e.key === 'Tab' && modalState.activeModal) {
        const focusables = getFocusableModalElements(modalState.activeModal);
        if (focusables.length === 0) return;
        const firstEl = focusables[0];
        const lastEl = focusables[focusables.length - 1];
        if (e.shiftKey) {
          if (document.activeElement === firstEl || !modalState.activeModal.contains(document.activeElement)) {
            e.preventDefault();
            lastEl.focus();
          }
        } else if (
          document.activeElement === lastEl ||
          !modalState.activeModal.contains(document.activeElement)
        ) {
          e.preventDefault();
          firstEl.focus();
        }
      }
    });
  }

  // Application Entrypoint Initialization
  document.addEventListener('DOMContentLoaded', () => {
    initElements();
    initTheme();
    initStartupAnimation();
    initNavigation();
    initModeSelection();
    initProfileSelection();
    initFormatSelection();
    initBitrateSelection();
    initArtworkHandlers();
    initMetadataEditorHandlers();
    initInputHandlers();
    bindActionListeners();
    initLibrary();
    initLegalModals();
  });
})();
