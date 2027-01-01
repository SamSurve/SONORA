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
    videoContainer: 'mp4',
    videoResolution: 'best',
    metadata: null,
    playlistSync: null,
    syncChangesExpanded: false,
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

  // Multi-job concurrent manager registry (M31)
  const activeJobs = new Map();
  const TERMINAL_JOB_STATES = new Set(['completed', 'failed', 'cancelled', 'expired']);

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
    elements.mediaUploadInput = document.getElementById('media-upload-input');
    elements.uploadSubmitBtn = document.getElementById('upload-submit-btn');
    elements.cancelInspectingBtn = document.getElementById('cancel-inspecting-btn');
    elements.downloadForm = document.getElementById('download-form');
    elements.modeChips = document.querySelectorAll('.mode-chip');
    elements.profileChips = document.querySelectorAll('.profile-chip');
    elements.profileNote = document.getElementById('profile-note');
    elements.formatChips = document.querySelectorAll('.format-chip');
    elements.bitrateSelect = document.getElementById('bitrate-select');
    elements.videoOptionsPanel = document.getElementById('video-options-panel');
    elements.videoContainerSelect = document.getElementById('video-container-select');
    elements.videoResolutionSelect = document.getElementById('video-resolution-select');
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
    elements.playlistSyncPanel = document.getElementById('playlist-sync-panel');
    elements.syncLastDownloaded = document.getElementById('sync-last-downloaded');
    elements.syncDownloadedCount = document.getElementById('sync-downloaded-count');
    elements.syncNewCount = document.getElementById('sync-new-count');
    elements.syncFailedCount = document.getElementById('sync-failed-count');
    elements.syncMissingStat = document.getElementById('sync-missing-stat');
    elements.syncMissingCount = document.getElementById('sync-missing-count');
    elements.syncViewChangesBtn = document.getElementById('sync-view-changes-btn');
    elements.syncChangesDrawer = document.getElementById('sync-changes-drawer');
    elements.syncDownloadNewBtn = document.getElementById('sync-download-new-btn');
    elements.syncRetryFailedBtn = document.getElementById('sync-retry-failed-btn');
    elements.syncDownloadFullBtn = document.getElementById('sync-download-full-btn');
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
    elements.dlBytes = document.getElementById('dl-bytes');
    elements.dlSpeed = document.getElementById('dl-speed');
    elements.dlEta = document.getElementById('dl-eta');
    elements.dlTracksProgress = document.getElementById('dl-tracks-progress');
    elements.queueAnotherBtn = document.getElementById('queue-another-btn');
    elements.cancelDownloadBtn = document.getElementById('cancel-download-btn');
    elements.activeJobsTray = document.getElementById('active-jobs-tray');
    elements.activeJobsCount = document.getElementById('active-jobs-count');
    elements.activeJobsList = document.getElementById('active-jobs-list');
    elements.trayClearDoneBtn = document.getElementById('tray-clear-done-btn');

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
    elements.libraryMediaTypeFilter = document.getElementById('library-media-type-filter');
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
    } else if (fmt === 'mp4' || fmt === 'mkv' || fmt === 'webm') {
      options = [
        {
          value: context.videoResolution === 'best' ? 'best' : `${context.videoResolution}p`,
          label:
            context.videoResolution === 'best'
              ? `Best Available (${fmt.toUpperCase()})`
              : `Max ${context.videoResolution}p (${fmt.toUpperCase()})`,
        },
      ];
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
    } else if (profile === 'raw_video' || format === 'mp4' || format === 'mkv' || format === 'webm') {
      const containerLabel = String(context.videoContainer || format || 'mp4').toUpperCase();
      const resLabel =
        context.videoResolution && context.videoResolution !== 'best'
          ? `up to ${context.videoResolution}p`
          : 'best available resolution';
      elements.qualityNote.textContent =
        `Raw Video profile: preserves ${containerLabel} video and audio streams (${resLabel}, no upscaling).`;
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
    const videoFmt = context.videoContainer || 'mp4';
    const videoQual =
      context.videoResolution && context.videoResolution !== 'best'
        ? `${context.videoResolution}p`
        : 'best';
    const profileToFormat = {
      audiophile: { format: 'flac', quality: 'lossless', formatChip: 'flac' },
      standard: { format: 'mp3_320', quality: '320', formatChip: 'mp3_320' },
      space_saver: { format: 'm4a', quality: '128', formatChip: 'm4a' },
      raw_video: { format: videoFmt, quality: videoQual, formatChip: null },
    };
    const mapping = profileToFormat[profile] || profileToFormat.standard;
    context.targetFormat = mapping.format;
    context.quality = mapping.quality;

    const matchingFormatChip = mapping.formatChip
      ? findChipByAttr(elements.formatChips, 'data-format', mapping.formatChip)
      : null;
    setChipGroupSelection(elements.formatChips, matchingFormatChip);
    populateBitrateOptions(context.targetFormat, context.quality);
    updateVideoPanelState();
    updateQualityNoteForFormat(context.targetFormat, profile);
  }

  function updateVideoResolutionOptions(availableHeights) {
    if (!elements.videoResolutionSelect) return;
    const heights = Array.isArray(availableHeights)
      ? availableHeights.map((h) => parseInt(h, 10)).filter((h) => !isNaN(h) && h > 0)
      : [];
    const maxHeight = heights.length > 0 ? Math.max(...heights) : null;
    const options = Array.from(elements.videoResolutionSelect.options);
    let currentStillValid = false;
    options.forEach((opt) => {
      if (opt.value === 'best') {
        opt.disabled = false;
        if (context.videoResolution === 'best') currentStillValid = true;
        return;
      }
      const optHeight = parseInt(opt.value, 10);
      const allowed = maxHeight === null || optHeight <= maxHeight;
      opt.disabled = !allowed;
      if (allowed && String(opt.value) === String(context.videoResolution)) {
        currentStillValid = true;
      }
    });
    if (!currentStillValid) {
      context.videoResolution = 'best';
      elements.videoResolutionSelect.value = 'best';
      if (context.selectedProfile === 'raw_video') {
        context.quality = 'best';
        populateBitrateOptions(context.targetFormat, context.quality);
      }
    }
  }

  function updateVideoPanelState() {
    if (!elements.videoOptionsPanel) return;
    const isVideo =
      context.selectedProfile === 'raw_video' ||
      context.targetFormat === 'mp4' ||
      context.targetFormat === 'mkv' ||
      context.targetFormat === 'webm';
    elements.videoOptionsPanel.classList.toggle('is-active', isVideo);
    if (elements.videoContainerSelect) {
      elements.videoContainerSelect.value = context.videoContainer || 'mp4';
    }
    if (elements.videoResolutionSelect) {
      elements.videoResolutionSelect.value = context.videoResolution || 'best';
    }
  }

  function initVideoOptions() {
    const syncFromVideoControls = () => {
      if (elements.videoContainerSelect) {
        context.videoContainer = elements.videoContainerSelect.value || 'mp4';
      }
      if (elements.videoResolutionSelect) {
        context.videoResolution = elements.videoResolutionSelect.value || 'best';
      }
      const rawVideoChip = findChipByAttr(elements.profileChips, 'data-profile', 'raw_video');
      if (rawVideoChip) {
        selectProfileChip(rawVideoChip);
      } else {
        context.selectedProfile = 'raw_video';
        context.targetFormat = context.videoContainer;
        context.quality =
          context.videoResolution === 'best' ? 'best' : `${context.videoResolution}p`;
      }
      updateVideoPanelState();
    };

    if (elements.videoContainerSelect) {
      elements.videoContainerSelect.addEventListener('change', syncFromVideoControls);
    }
    if (elements.videoResolutionSelect) {
      elements.videoResolutionSelect.addEventListener('change', syncFromVideoControls);
    }
    updateVideoPanelState();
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
    } else if (!['mp4', 'mkv', 'webm'].includes(fmt) && srcBitrate > 0) {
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
    updateVideoPanelState();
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

    if (elements.uploadSubmitBtn) {
      elements.uploadSubmitBtn.addEventListener('click', handleMediaUploadSubmit);
    }
  }

  async function handleMediaUploadSubmit() {
    if (!elements.mediaUploadInput || context.isSubmittingJob) return;
    const file = elements.mediaUploadInput.files && elements.mediaUploadInput.files[0];
    if (!file) {
      showError('Please choose an audio or video file to upload.');
      return;
    }

    const maxBytes = 512 * 1024 * 1024;
    if (file.size > maxBytes) {
      showError('Selected file exceeds the 512 MB upload size limit.');
      return;
    }

    context.isSubmittingJob = true;
    if (elements.uploadSubmitBtn) {
      elements.uploadSubmitBtn.disabled = true;
      elements.uploadSubmitBtn.textContent = 'Uploading...';
    }

    setState(States.DOWNLOADING);
    elements.dlTitle.textContent = file.name;
    elements.dlStatusText.textContent = 'Uploading & converting local media...';
    elements.progressBarFill.style.width = '10%';
    elements.progressPercent.textContent = '10%';
    if (elements.progressBarTrack) {
      elements.progressBarTrack.setAttribute('aria-valuenow', '10');
    }

    try {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('format', context.targetFormat || 'mp3_320');
      formData.append('quality', context.quality || '320');
      if (context.selectedProfile) {
        formData.append('profile', context.selectedProfile);
      }
      const isVideoJob =
        context.selectedProfile === 'raw_video' ||
        ['mp4', 'mkv', 'webm'].includes(String(context.targetFormat || '').toLowerCase());
      if (isVideoJob) {
        formData.append('video_container', context.videoContainer || context.targetFormat || 'mp4');
        formData.append(
          'video_resolution',
          context.videoResolution && context.videoResolution !== 'best'
            ? `${context.videoResolution}p`
            : 'best'
        );
      }

      const res = await fetch('/api/v1/uploads/jobs', {
        method: 'POST',
        body: formData,
      });
      const json = await res.json();
      if (!res.ok) {
        showError(json?.detail?.message || `Upload failed (HTTP ${res.status}).`);
        return;
      }

      context.currentJobId = json.data.job_id;
      if (elements.dlStatusText) {
        const qPos = json.data.queue_position;
        elements.dlStatusText.textContent = qPos
          ? `Status: queued (#${qPos} in queue)`
          : 'Status: queued';
      }
      startTrackingJob(context.currentJobId, {
        title:
          (elements.metaTitle && elements.metaTitle.value.trim()) ||
          (file && file.name) ||
          'Uploaded Media',
        format: context.targetFormat,
        quality: context.quality,
        status: json.data.status || 'queued',
        queuePosition: json.data.queue_position || null,
      });
    } catch (err) {
      console.error('Media upload failed:', err);
      showError('Network error while uploading media file.');
    } finally {
      context.isSubmittingJob = false;
      if (elements.uploadSubmitBtn) {
        elements.uploadSubmitBtn.disabled = false;
        elements.uploadSubmitBtn.textContent = 'Upload & Convert';
      }
    }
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
      context.playlistSync = null;
      context.syncChangesExpanded = false;

      if (context.metadata && context.metadata.is_playlist) {
        try {
          const syncResp = await fetch('/api/v1/playlists/sync', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, is_playlist: true, fetch_all: true }),
            signal: controller.signal,
          });
          if (syncResp.ok) {
            const syncJson = await syncResp.json();
            if (syncJson && syncJson.data) {
              context.playlistSync = syncJson.data;
              if (Array.isArray(syncJson.data.tracks) && syncJson.data.tracks.length > 0) {
                context.metadata.tracks = syncJson.data.tracks;
                context.metadata.track_count = syncJson.data.tracks.length;
              }
            }
          }
        } catch (syncErr) {
          if (syncErr && syncErr.name === 'AbortError') throw syncErr;
        }
      }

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

    updateVideoResolutionOptions(data.available_video_heights || []);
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

    if (data.is_playlist) {
      const availableCount = Array.isArray(data.tracks) ? data.tracks.length : 0;
      const unavailableCount = Number(data.unavailable_count || 0);
      elements.readyBadge.textContent =
        unavailableCount > 0
          ? `Playlist (${availableCount} tracks, ${unavailableCount} unavailable)`
          : `Playlist (${availableCount} tracks)`;
      renderPlaylistSyncPanel();
      elements.playlistContainer.style.display = 'block';
      renderPlaylistItems(Array.isArray(data.tracks) ? data.tracks : []);
    } else {
      if (elements.playlistSyncPanel) {
        elements.playlistSyncPanel.style.display = 'none';
      }
      elements.readyBadge.textContent = 'Single Track';
      elements.playlistContainer.style.display = 'none';
      context.selectedTrackIndices = [1];
      if (elements.startDownloadBtn) {
        elements.startDownloadBtn.disabled = false;
        elements.startDownloadBtn.title = '';
      }
    }
  }

  function renderSyncChangesDrawer() {
    if (!elements.syncChangesDrawer) return;
    const sync = context.playlistSync;
    elements.syncChangesDrawer.replaceChildren();
    if (!sync || !context.syncChangesExpanded) {
      elements.syncChangesDrawer.style.display = 'none';
      return;
    }

    const groups = [
      { label: 'New Tracks', items: sync.new_tracks || [], badge: 'New' },
      { label: 'Previously Failed Tracks', items: sync.failed_tracks || [], badge: 'Failed' },
      {
        label: 'Removed Online (Local Preserved)',
        items: sync.missing_online_tracks || [],
        badge: 'Removed',
      },
    ];

    let renderedAny = false;
    groups.forEach((group) => {
      if (!group.items.length) return;
      renderedAny = true;
      const heading = document.createElement('div');
      heading.style.fontWeight = '600';
      heading.style.marginTop = '0.35rem';
      heading.textContent = `${group.label} (${group.items.length})`;
      elements.syncChangesDrawer.appendChild(heading);

      group.items.forEach((t) => {
        const row = document.createElement('div');
        row.textContent = `[${group.badge}] ${t.index ? `${t.index}. ` : ''}${t.title || 'Untitled Track'}`;
        elements.syncChangesDrawer.appendChild(row);
      });
    });

    if (!renderedAny) {
      const emptyNote = document.createElement('div');
      emptyNote.textContent = 'No changes detected — all tracks match your downloaded history.';
      elements.syncChangesDrawer.appendChild(emptyNote);
    }
    elements.syncChangesDrawer.style.display = 'block';
  }

  function renderPlaylistSyncPanel() {
    if (!elements.playlistSyncPanel) return;
    const sync = context.playlistSync;
    if (!sync || !sync.known_playlist) {
      elements.playlistSyncPanel.style.display = 'none';
      return;
    }

    const summary = sync.summary || {};
    const downloadedCount = Number(summary.downloaded_count || 0);
    const newCount = Number(summary.new_count || 0);
    const failedCount = Number(summary.failed_count || 0);
    const missingCount = Number(summary.missing_online_count || 0);

    if (elements.syncDownloadedCount) {
      elements.syncDownloadedCount.textContent = String(downloadedCount);
    }
    if (elements.syncNewCount) {
      elements.syncNewCount.textContent = String(newCount);
    }
    if (elements.syncFailedCount) {
      elements.syncFailedCount.textContent = String(failedCount);
    }
    if (elements.syncMissingStat && elements.syncMissingCount) {
      elements.syncMissingStat.style.display = missingCount > 0 ? 'flex' : 'none';
      elements.syncMissingCount.textContent = String(missingCount);
    }
    if (elements.syncLastDownloaded) {
      elements.syncLastDownloaded.textContent = sync.last_downloaded_at
        ? `Last downloaded ${new Date(sync.last_downloaded_at).toLocaleDateString()}`
        : 'Synced with local history';
    }

    if (elements.syncDownloadNewBtn) {
      elements.syncDownloadNewBtn.disabled = newCount === 0;
      elements.syncDownloadNewBtn.textContent =
        newCount > 0
          ? `DOWNLOAD NEW SONGS (${newCount})`
          : 'DOWNLOAD NEW SONGS (0 New)';
      elements.syncDownloadNewBtn.onclick = () => startSyncDownload('new_only');
    }
    if (elements.syncRetryFailedBtn) {
      elements.syncRetryFailedBtn.disabled = false;
      elements.syncRetryFailedBtn.style.display = failedCount > 0 ? 'inline-flex' : 'none';
      elements.syncRetryFailedBtn.textContent = `Retry Failed Tracks (${failedCount})`;
      elements.syncRetryFailedBtn.onclick = () => startSyncDownload('retry_failed');
    }
    if (elements.syncDownloadFullBtn) {
      elements.syncDownloadFullBtn.disabled = false;
      elements.syncDownloadFullBtn.onclick = () => startSyncDownload('full');
    }
    if (elements.syncViewChangesBtn) {
      elements.syncViewChangesBtn.textContent = context.syncChangesExpanded
        ? 'Hide Changes'
        : 'View Changes';
      elements.syncViewChangesBtn.onclick = () => {
        context.syncChangesExpanded = !context.syncChangesExpanded;
        elements.syncViewChangesBtn.textContent = context.syncChangesExpanded
          ? 'Hide Changes'
          : 'View Changes';
        renderSyncChangesDrawer();
      };
    }

    renderSyncChangesDrawer();
    elements.playlistSyncPanel.style.display = 'flex';
  }

  async function startSyncDownload(mode) {
    if (!context.metadata || context.isSubmittingJob) return;
    context.isSubmittingJob = true;
    if (elements.syncDownloadNewBtn) elements.syncDownloadNewBtn.disabled = true;
    if (elements.syncRetryFailedBtn) elements.syncRetryFailedBtn.disabled = true;
    if (elements.syncDownloadFullBtn) elements.syncDownloadFullBtn.disabled = true;

    let statusNoteOverride = null;
    try {
      const isVideoJob =
        context.selectedProfile === 'raw_video' ||
        ['mp4', 'mkv', 'webm'].includes(String(context.targetFormat || '').toLowerCase());
      const payload = {
        url: context.metadata.url,
        mode,
        format: context.targetFormat,
        quality: context.quality,
        profile: context.selectedProfile,
      };
      if (isVideoJob) {
        payload.video_container = context.videoContainer || context.targetFormat || 'mp4';
        payload.video_resolution =
          context.videoResolution && context.videoResolution !== 'best'
            ? `${context.videoResolution}p`
            : 'best';
      }

      const resp = await fetch('/api/v1/playlists/sync/download', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const json = await resp.json();
      if (!resp.ok) {
        showError(json.detail?.message || 'Failed to start playlist sync download.');
        return;
      }
      if (json.data && json.data.up_to_date) {
        statusNoteOverride = 'Already up to date — no duplicate downloads.';
        return;
      }
      if (json.data && json.data.job_id) {
        context.currentJobId = json.data.job_id;
        setState(States.DOWNLOADING);
        startTrackingJob(context.currentJobId, {
          title: context.metadata.title || 'Playlist Sync',
          format: payload.format,
          quality: payload.quality,
          status: json.data.status || 'queued',
          queuePosition: json.data.queue_position || null,
        });
      }
    } catch (err) {
      showError('Network error starting playlist sync download.');
    } finally {
      context.isSubmittingJob = false;
      renderPlaylistSyncPanel();
      if (statusNoteOverride && elements.syncLastDownloaded) {
        elements.syncLastDownloaded.textContent = statusNoteOverride;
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
      if (track.sync_status === 'new' || track.sync_status === 'downloaded' || track.sync_status === 'failed') {
        const syncPill = document.createElement('span');
        syncPill.className = `track-sync-pill sync-${track.sync_status}`;
        syncPill.textContent =
          track.sync_status === 'new'
            ? 'New'
            : track.sync_status === 'downloaded'
              ? 'Downloaded'
              : 'Failed';
        trackBtn.appendChild(syncPill);
      }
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

  function showArtworkValidationError(message) {
    if (elements.readyConversionWarning) {
      elements.readyConversionWarning.textContent = message;
      elements.readyConversionWarning.style.display = 'block';
    }
  }

  function handleArtworkFile(file) {
    const validMimes = ['image/jpeg', 'image/png', 'image/webp'];
    if (!validMimes.includes(file.type)) {
      showArtworkValidationError(
        'Unsupported image format. Please select a JPEG, PNG, or WEBP image.'
      );
      return;
    }

    // 10 MB limit
    if (file.size > 10 * 1024 * 1024) {
      showArtworkValidationError('Artwork image exceeds 10 MB maximum size limit.');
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
      const isVideoJob =
        context.selectedProfile === 'raw_video' ||
        ['mp4', 'mkv', 'webm'].includes(String(context.targetFormat || '').toLowerCase());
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
        tracks: Array.isArray(context.metadata.tracks)
          ? context.metadata.tracks
              .filter(
                (t) =>
                  !context.metadata.is_playlist ||
                  context.selectedTrackIndices.includes(t.index)
              )
              .map((t) => ({
                index: t.index,
                id: t.id || null,
                url: t.url || null,
                artist: t.artist || null,
                title:
                  (context.playlistTrackOverrides[t.index] &&
                    context.playlistTrackOverrides[t.index].title) ||
                  t.title ||
                  `Track ${t.index}`,
                duration_seconds: t.duration_seconds || 0,
              }))
          : null,
      };
      if (isVideoJob) {
        payload.video_container = context.videoContainer || context.targetFormat || 'mp4';
        payload.video_resolution =
          context.videoResolution && context.videoResolution !== 'best'
            ? `${context.videoResolution}p`
            : 'best';
        if (Array.isArray(context.metadata.available_video_heights)) {
          payload.available_heights = context.metadata.available_video_heights;
        }
      }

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
      if (elements.dlStatusText) {
        const qPos = json.data.queue_position;
        elements.dlStatusText.textContent = qPos
          ? `Status: queued (#${qPos} in queue)`
          : 'Status: queued';
      }
      startTrackingJob(context.currentJobId, {
        title: displayTitle,
        format: isVideoJob
          ? context.videoContainer || context.targetFormat || 'mp4'
          : context.targetFormat,
        quality: isVideoJob ? context.videoResolution || 'best' : context.quality,
        status: json.data.status || 'queued',
        queuePosition: json.data.queue_position || null,
      });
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

  // Per-Job Multi-Stream Manager (M31)
  function stopJobStream(jobId, deferCloseMs = 0) {
    const entry = activeJobs.get(jobId);
    if (!entry) return;
    if (entry.pollInterval) {
      clearInterval(entry.pollInterval);
      entry.pollInterval = null;
    }
    entry.sseActive = false;
    const es = entry.eventSource;
    entry.eventSource = null;
    if (es) {
      es.onmessage = null;
      es.onerror = () => {
        try {
          es.close();
        } catch (_err) {
          // ignore
        }
      };
      if (deferCloseMs > 0) {
        setTimeout(() => {
          try {
            es.close();
          } catch (_err) {
            // ignore
          }
        }, deferCloseMs);
      } else {
        try {
          es.close();
        } catch (_err) {
          // ignore
        }
      }
    }
  }

  function stopTrackingJob(jobId, options = {}) {
    stopJobStream(jobId);
    if (options.remove) {
      activeJobs.delete(jobId);
    }
    if (context.currentJobId === jobId && options.remove) {
      context.eventSource = null;
      context.ssePollInterval = null;
    }
    renderActiveJobsTray();
  }

  function applyTrackedJobEvent(jobId, data) {
    const entry = activeJobs.get(jobId);
    if (!entry || !data) return;

    const status = data.status || data.stage || entry.status || 'downloading';
    entry.status = status;
    entry.progress =
      typeof data.progress === 'number' ? Math.min(100, Math.max(0, data.progress)) : entry.progress;
    const rawTitle = data.current_title || data.title;
    if (
      rawTitle &&
      status !== 'failed' &&
      status !== 'cancelled' &&
      rawTitle !== 'Cancelled' &&
      rawTitle !== 'Preparing download...'
    ) {
      entry.title = rawTitle;
    }
    entry.speed = data.speed !== undefined && data.speed !== null ? data.speed : entry.speed;
    entry.eta = data.eta !== undefined ? data.eta : entry.eta;
    if (data.downloaded_bytes !== undefined) entry.downloadedBytes = data.downloaded_bytes;
    if (data.total_bytes !== undefined) entry.totalBytes = data.total_bytes;
    if (data.file_size !== undefined) entry.fileSize = data.file_size;
    entry.queuePosition = status === 'queued' ? data.queue_position || entry.queuePosition : null;
    if (Array.isArray(data.tracks)) entry.tracks = data.tracks;
    if (data.error_message) entry.errorMessage = data.error_message;

    const isTerminal = TERMINAL_JOB_STATES.has(status);
    if (isTerminal) {
      stopJobStream(jobId, 200);
      fetchLibraryJobs();
    }

    renderActiveJobsTray();

    if (context.currentJobId === jobId) {
      updateProgressUI(data);
      if (status === 'completed') {
        renderCompletedState(data, jobId);
      } else if (status === 'failed') {
        showError(data.error_message || 'Download task failed.');
      } else if (status === 'cancelled') {
        setState(States.CANCELLED);
      }
    }
  }

  function focusTrackedJob(jobId) {
    const entry = activeJobs.get(jobId);
    if (!entry) return;
    context.currentJobId = jobId;
    const snapshot = {
      job_id: entry.jobId,
      status: entry.status,
      progress: entry.progress,
      speed: entry.speed,
      eta: entry.eta,
      downloaded_bytes: entry.downloadedBytes,
      total_bytes: entry.totalBytes,
      file_size: entry.fileSize,
      queue_position: entry.queuePosition,
      current_title: entry.title,
      title: entry.title,
      tracks: entry.tracks,
      error_message: entry.errorMessage,
    };

    if (entry.status === 'completed') {
      renderCompletedState(snapshot, jobId);
    } else if (entry.status === 'failed') {
      showError(entry.errorMessage || 'Download task failed.');
    } else if (entry.status === 'cancelled') {
      setState(States.CANCELLED);
    } else {
      setState(States.DOWNLOADING);
      updateProgressUI(snapshot);
    }
    renderActiveJobsTray();
  }

  function renderActiveJobsTray() {
    if (!elements.activeJobsTray || !elements.activeJobsList) return;
    if (activeJobs.size === 0) {
      elements.activeJobsTray.style.display = 'none';
      elements.activeJobsList.replaceChildren();
      if (elements.activeJobsCount) elements.activeJobsCount.textContent = '0';
      return;
    }

    elements.activeJobsTray.style.display = 'block';
    let runningCount = 0;
    const cards = [];

    activeJobs.forEach((entry) => {
      const isTerminal = TERMINAL_JOB_STATES.has(entry.status);
      if (!isTerminal) runningCount += 1;

      const card = document.createElement('div');
      card.className = 'active-job-card';
      if (entry.jobId === context.currentJobId) {
        card.classList.add('is-focused');
      }
      card.setAttribute('data-job-id', entry.jobId);
      card.setAttribute('data-job-status', entry.status || 'queued');
      card.setAttribute('data-sse-active', String(Boolean(entry.sseActive)));

      const topRow = document.createElement('div');
      topRow.className = 'active-job-top';

      const titleSpan = document.createElement('span');
      titleSpan.className = 'active-job-title';
      titleSpan.textContent = entry.title || 'Media Download';

      const badge = document.createElement('span');
      const statusToken = normalizeStatusToken(entry.status || 'queued', 'queued');
      badge.className = `status-badge status-${statusToken}`;
      badge.textContent =
        entry.status === 'queued' && entry.queuePosition
          ? `queued #${entry.queuePosition}`
          : entry.status || 'queued';

      topRow.appendChild(titleSpan);
      topRow.appendChild(badge);
      card.appendChild(topRow);

      const barTrack = document.createElement('div');
      barTrack.className = 'progress-bar-track';
      const barFill = document.createElement('div');
      barFill.className = 'progress-bar-fill';
      const pct = entry.status === 'completed' ? 100 : Math.round(entry.progress || 0);
      barFill.style.width = `${pct}%`;
      barTrack.appendChild(barFill);
      card.appendChild(barTrack);

      const metaRow = document.createElement('div');
      metaRow.className = 'active-job-meta';
      const leftMeta = document.createElement('span');
      leftMeta.textContent = `${pct}% • ${String(entry.format || 'mp3').toUpperCase()}`;
      const rightMeta = document.createElement('span');
      if (entry.status === 'completed') {
        const finalSize = entry.fileSize || entry.totalBytes || entry.downloadedBytes;
        rightMeta.textContent = finalSize ? formatBytes(finalSize) : 'Ready';
      } else if (!isTerminal) {
        rightMeta.textContent = formatSpeedText(entry.speed);
      } else {
        rightMeta.textContent = entry.status;
      }
      metaRow.appendChild(leftMeta);
      metaRow.appendChild(rightMeta);
      card.appendChild(metaRow);

      const actionsRow = document.createElement('div');
      actionsRow.className = 'active-job-actions';

      const focusBtn = document.createElement('button');
      focusBtn.type = 'button';
      focusBtn.className = 'btn btn-secondary btn-sm tray-focus-btn';
      focusBtn.textContent = 'View';
      focusBtn.addEventListener('click', () => focusTrackedJob(entry.jobId));
      actionsRow.appendChild(focusBtn);

      if (!isTerminal) {
        const cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'btn btn-danger-outline btn-sm tray-cancel-btn';
        cancelBtn.textContent = 'Cancel';
        cancelBtn.addEventListener('click', () => cancelDownload(entry.jobId, cancelBtn));
        actionsRow.appendChild(cancelBtn);
      } else {
        if (entry.status === 'completed') {
          const dlLink = document.createElement('a');
          dlLink.className = 'btn btn-primary btn-sm tray-download-link';
          const safeHref = sanitizeDownloadPath(
            `/api/v1/downloads/${encodeURIComponent(entry.jobId)}/file`
          );
          if (safeHref) {
            dlLink.href = safeHref;
            dlLink.setAttribute('download', '');
          }
          dlLink.textContent = 'Download';
          actionsRow.appendChild(dlLink);
        }
        const dismissBtn = document.createElement('button');
        dismissBtn.type = 'button';
        dismissBtn.className = 'btn btn-secondary btn-sm tray-dismiss-btn';
        dismissBtn.textContent = 'Dismiss';
        dismissBtn.addEventListener('click', () => stopTrackingJob(entry.jobId, { remove: true }));
        actionsRow.appendChild(dismissBtn);
      }

      card.appendChild(actionsRow);
      cards.push(card);
    });

    if (elements.activeJobsCount) {
      elements.activeJobsCount.textContent =
        runningCount > 0 ? `${runningCount} active` : `${activeJobs.size} done`;
    }
    elements.activeJobsList.replaceChildren(...cards);
  }

  function startTrackingJob(jobId, initialMeta = {}) {
    if (!jobId) return;
    const prev = activeJobs.get(jobId);
    if (prev) {
      stopJobStream(jobId);
    }

    const entry = {
      jobId,
      title: initialMeta.title || prev?.title || 'Media Download',
      format: initialMeta.format || prev?.format || context.targetFormat || 'mp3',
      quality: initialMeta.quality || prev?.quality || context.quality || 'best',
      status: initialMeta.status || 'queued',
      progress: 0,
      speed: 0,
      eta: null,
      downloadedBytes: null,
      totalBytes: null,
      fileSize: null,
      queuePosition: initialMeta.queuePosition || null,
      tracks: null,
      errorMessage: null,
      eventSource: null,
      pollInterval: null,
      sseActive: true,
    };
    activeJobs.set(jobId, entry);
    renderActiveJobsTray();

    const sseUrl = `/api/v1/jobs/${encodeURIComponent(jobId)}/events`;
    const es = new EventSource(sseUrl);
    entry.eventSource = es;
    if (context.currentJobId === jobId) {
      context.eventSource = es;
    }

    es.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        applyTrackedJobEvent(jobId, data);
      } catch (e) {
        console.error('Error parsing SSE event:', e);
      }
    };

    es.onerror = () => {
      const currentEntry = activeJobs.get(jobId);
      if (!currentEntry || TERMINAL_JOB_STATES.has(currentEntry.status)) {
        stopJobStream(jobId);
        renderActiveJobsTray();
        return;
      }
      console.warn('SSE connection interrupted, falling back to polling for job', jobId);
      if (currentEntry.eventSource) {
        currentEntry.eventSource.close();
        currentEntry.eventSource = null;
      }
      startPollingFallback(jobId);
    };
  }

  // Real-Time SSE Listener (delegates to multi-job tracker for focused job)
  function connectSSE(jobId) {
    startTrackingJob(jobId, {
      title: context.metadata?.title || elements.dlTitle?.textContent || 'Media Download',
      format: context.targetFormat,
      quality: context.quality,
    });
  }

  // Maximum retry parameters for SSE polling fallback (CRIT-02)
  const MAX_POLL_FAILURES = 5;
  const MAX_POLL_404_RETRIES = 2;
  const MAX_POLL_ATTEMPTS = 180; // 6 minutes maximum polling duration
  const POLL_INTERVAL_MS = 2000;

  function startPollingFallback(jobId) {
    const entry = activeJobs.get(jobId);
    if (entry && entry.pollInterval) {
      clearInterval(entry.pollInterval);
      entry.pollInterval = null;
    }

    let consecutiveErrors = 0;
    let consecutive404s = 0;
    let pollAttempts = 0;

    const timerId = setInterval(async () => {
      const tracked = activeJobs.get(jobId);
      if (!tracked || TERMINAL_JOB_STATES.has(tracked.status)) {
        clearInterval(timerId);
        if (tracked) {
          tracked.pollInterval = null;
          tracked.sseActive = false;
          renderActiveJobsTray();
        }
        return;
      }

      pollAttempts += 1;
      if (pollAttempts > MAX_POLL_ATTEMPTS) {
        stopJobStream(jobId);
        tracked.status = 'failed';
        tracked.errorMessage = 'Download monitoring timed out.';
        renderActiveJobsTray();
        if (context.currentJobId === jobId) {
          showError('Download monitoring timed out. Please verify the download or retry.');
        }
        return;
      }

      try {
        const res = await fetch(`/api/v1/jobs/${encodeURIComponent(jobId)}`);
        const json = await res.json();
        if (res.ok && json.data) {
          consecutiveErrors = 0;
          consecutive404s = 0;
          applyTrackedJobEvent(jobId, json.data);
        } else if (res.status === 404) {
          consecutive404s += 1;
          if (consecutive404s >= MAX_POLL_404_RETRIES) {
            stopJobStream(jobId);
            tracked.status = 'failed';
            tracked.errorMessage = 'Download job was not found or has expired.';
            renderActiveJobsTray();
            if (context.currentJobId === jobId) {
              showError('Download job was not found or has expired. Please try again.');
            }
          }
        } else {
          consecutiveErrors += 1;
          if (consecutiveErrors >= MAX_POLL_FAILURES) {
            stopJobStream(jobId);
            tracked.status = 'failed';
            tracked.errorMessage = 'Server error while checking download progress.';
            renderActiveJobsTray();
            if (context.currentJobId === jobId) {
              showError('Server error while checking download progress. Please try again later.');
            }
          }
        }
      } catch (err) {
        console.error('Polling error:', err);
        consecutiveErrors += 1;
        if (consecutiveErrors >= MAX_POLL_FAILURES) {
          stopJobStream(jobId);
          tracked.status = 'failed';
          tracked.errorMessage = 'Lost network connection to server.';
          renderActiveJobsTray();
          if (context.currentJobId === jobId) {
            showError('Lost network connection to server. Please check your connection.');
          }
        }
      }
    }, POLL_INTERVAL_MS);

    if (entry) {
      entry.pollInterval = timerId;
    }
    if (context.currentJobId === jobId) {
      context.ssePollInterval = timerId;
    }
  }

  function closeSSE(targetJobId = null) {
    const jid = targetJobId || context.currentJobId;
    if (jid && activeJobs.has(jid)) {
      stopJobStream(jid);
      renderActiveJobsTray();
    }
    if (!targetJobId || targetJobId === context.currentJobId) {
      if (context.eventSource) {
        context.eventSource.close();
        context.eventSource = null;
      }
      if (context.ssePollInterval) {
        clearInterval(context.ssePollInterval);
        context.ssePollInterval = null;
      }
    }
  }

  function renderLiveTrackStatuses(tracks) {
    if (!elements.dlTracksProgress) return;
    if (!Array.isArray(tracks) || tracks.length <= 1) {
      elements.dlTracksProgress.style.display = 'none';
      elements.dlTracksProgress.replaceChildren();
      return;
    }
    elements.dlTracksProgress.style.display = 'flex';
    const rows = tracks.map((t) => {
      const row = document.createElement('div');
      row.className = 'dl-track-row';
      const titleSpan = document.createElement('span');
      titleSpan.className = 'dl-track-title';
      titleSpan.textContent = `${t.track_index}. ${t.track_title || `Track ${t.track_index}`}`;
      const badge = document.createElement('span');
      const statusToken = normalizeStatusToken(t.status || 'pending', 'pending');
      badge.className = `status-badge status-${statusToken}`;
      badge.textContent = t.status || 'pending';
      row.appendChild(titleSpan);
      row.appendChild(badge);
      return row;
    });
    elements.dlTracksProgress.replaceChildren(...rows);
  }

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(Number(bytes))) {
      return '0 B';
    }
    const num = Number(bytes);
    if (num <= 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    const idx = Math.min(units.length - 1, Math.floor(Math.log(num) / Math.log(1024)));
    const scaled = num / Math.pow(1024, idx);
    return `${idx === 0 ? scaled.toFixed(0) : scaled.toFixed(1)} ${units[idx]}`;
  }

  function formatSpeedText(speedBytes) {
    if (!speedBytes || Number(speedBytes) <= 0) return '0.0 MB/s';
    const mbps = Number(speedBytes) / (1024 * 1024);
    if (mbps < 0.1) {
      return `${(Number(speedBytes) / 1024).toFixed(1)} KB/s`;
    }
    return `${mbps.toFixed(1)} MB/s`;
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

    const jobStatus = data.status || 'downloading';
    if (jobStatus === 'queued' && data.queue_position) {
      elements.dlStatusText.textContent = `Status: queued (#${data.queue_position} in queue)`;
    } else {
      elements.dlStatusText.textContent = `Status: ${jobStatus}`;
    }

    if (elements.dlBytes) {
      const dlBytes = data.downloaded_bytes;
      const totBytes = data.total_bytes || data.file_size;
      if (dlBytes !== undefined && dlBytes !== null && totBytes !== undefined && totBytes !== null && totBytes > 0) {
        elements.dlBytes.textContent = `${formatBytes(dlBytes)} / ${formatBytes(totBytes)}`;
      } else if (dlBytes !== undefined && dlBytes !== null && dlBytes > 0) {
        elements.dlBytes.textContent = formatBytes(dlBytes);
      } else {
        elements.dlBytes.textContent = '0 B';
      }
    }

    if (data.speed !== undefined && data.speed !== null) {
      elements.dlSpeed.textContent = formatSpeedText(data.speed);
    }

    if (data.eta !== undefined && data.eta !== null) {
      elements.dlEta.textContent = `ETA: ${data.eta}s`;
    } else {
      elements.dlEta.textContent = 'ETA: --s';
    }

    if (Array.isArray(data.tracks)) {
      renderLiveTrackStatuses(data.tracks);
    }
  }

  // Cancel Download Handler
  async function cancelDownload(targetJobId = null, customBtn = null) {
    const jobId = targetJobId || context.currentJobId;
    if (!jobId) return;

    const btn = customBtn || (jobId === context.currentJobId ? elements.cancelDownloadBtn : null);
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Cancelling...';
    }

    try {
      const response = await fetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {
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
          closeSSE(jobId);
          const tracked = activeJobs.get(jobId);
          if (tracked) {
            tracked.status = 'cancelled';
            renderActiveJobsTray();
          }
          if (jobId === context.currentJobId) {
            showError(msg);
          }
        } else if (jobId === context.currentJobId && elements.dlStatusText) {
          elements.dlStatusText.textContent = msg;
        } else if (jobId === context.currentJobId) {
          showError(msg);
        }
        return;
      }

      closeSSE(jobId);
      const tracked = activeJobs.get(jobId);
      if (tracked) {
        tracked.status = 'cancelled';
        tracked.sseActive = false;
        renderActiveJobsTray();
      }
      if (jobId === context.currentJobId) {
        setState(States.CANCELLED);
      }
      fetchLibraryJobs();
    } catch (err) {
      console.error('Cancellation error:', err);
      if (jobId === context.currentJobId && elements.dlStatusText) {
        elements.dlStatusText.textContent =
          'Network error while cancelling download. Please try again.';
      }
    } finally {
      if (btn && btn.isConnected) {
        btn.disabled = false;
        btn.textContent = customBtn ? 'Cancel' : 'Cancel Download';
      }
    }
  }

  // Render Completed State
  function renderCompletedState(data, targetJobId = null) {
    const targetId = targetJobId || data?.job_id || context.currentJobId || '';
    const tracked = activeJobs.get(targetId);
    setState(States.COMPLETED);
    elements.completedTitle.textContent =
      data.title || data.current_title || tracked?.title || context.metadata?.title || 'Completed Audio File';
    const finalSize = data.file_size || data.total_bytes || data.downloaded_bytes;
    const sizeLabel = finalSize ? ` • Size: ${formatBytes(finalSize)}` : '';
    const fmtLabel = String(tracked?.format || context.targetFormat || 'mp3').toUpperCase();
    elements.completedMeta.textContent = `Format: ${fmtLabel} • Status: Ready${sizeLabel}`;

    const downloadUrl = sanitizeDownloadPath(
      `/api/v1/downloads/${encodeURIComponent(targetId)}/file`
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

  // Reset to Idle (keeps multi-job background streams running unless explicitly cleared)
  function resetToIdle(options = {}) {
    if (!options.keepTracking) {
      context.eventSource = null;
      context.ssePollInterval = null;
    }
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
    if (elements.dlTracksProgress) {
      elements.dlTracksProgress.replaceChildren();
      elements.dlTracksProgress.style.display = 'none';
    }

    if (elements.submitBtn) {
      elements.submitBtn.disabled = false;
      elements.submitBtn.textContent = 'Inspect';
    }
    if (elements.urlInput) {
      elements.urlInput.disabled = false;
      if (!options.keepUrl) {
        elements.urlInput.value = '';
      }
    }
    if (elements.startDownloadBtn) {
      elements.startDownloadBtn.disabled = false;
      elements.startDownloadBtn.textContent = 'Confirm & Download';
    }

    setState(States.IDLE);
    renderActiveJobsTray();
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
    if (elements.queueAnotherBtn) {
      elements.queueAnotherBtn.addEventListener('click', () => resetToIdle({ keepTracking: true }));
    }
    elements.cancelDownloadBtn.addEventListener('click', () => cancelDownload());
    if (elements.trayClearDoneBtn) {
      elements.trayClearDoneBtn.addEventListener('click', () => {
        activeJobs.forEach((entry, jid) => {
          if (TERMINAL_JOB_STATES.has(entry.status)) {
            stopJobStream(jid);
            activeJobs.delete(jid);
          }
        });
        renderActiveJobsTray();
      });
    }
    elements.resetBtn.addEventListener('click', () => resetToIdle({ keepTracking: true }));
    elements.errorRetryBtn.addEventListener('click', () =>
      resetToIdle({ keepTracking: true, keepUrl: true })
    );
    elements.cancelledResetBtn.addEventListener('click', () => resetToIdle({ keepTracking: true }));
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
    mediaType: '',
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
      if (libraryState.mediaType) params.append('media_type', libraryState.mediaType);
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
      const activeStatuses = new Set([
        'queued',
        'fetching_metadata',
        'downloading',
        'converting',
        'tagging',
      ]);
      items.forEach((job) => {
        if (job && job.id && activeStatuses.has(job.status) && !activeJobs.has(job.id)) {
          startTrackingJob(job.id, {
            title: job.title || 'Media Download',
            format: job.format || 'mp3',
            quality: job.quality || 'best',
            status: job.status,
            queuePosition: job.queue_position || null,
          });
        }
      });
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
      const metaParts = [];
      if (job.artist) metaParts.push(String(job.artist));
      if (job.duration_seconds && Number(job.duration_seconds) > 0) {
        const mins = Math.floor(Number(job.duration_seconds) / 60);
        const secs = Math.floor(Number(job.duration_seconds) % 60);
        metaParts.push(`${mins}:${String(secs).padStart(2, '0')}`);
      }
      if (job.media_type) metaParts.push(String(job.media_type).toUpperCase());
      metaParts.push(`ID: ${shortId}`);
      metaSpan.appendChild(document.createTextNode(`${metaParts.join(' • ')} • `));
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

      // Column 4: Tracks / Size
      const tdTracks = document.createElement('td');
      const tracksSpan = document.createElement('span');
      tracksSpan.style.fontSize = '0.85rem';
      const sizeSuffix = job.file_size ? ` • ${formatBytes(job.file_size)}` : '';
      tracksSpan.textContent = `${isPlaylist ? `${trackCount} tracks` : '1 track'}${sizeSuffix}`;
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
      if (job.file_size) {
        detailGrid.appendChild(createModalDetailItem('File Size', formatBytes(job.file_size)));
      }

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

          const titleWrap = document.createElement('div');
          titleWrap.style.display = 'flex';
          titleWrap.style.flexDirection = 'column';
          titleWrap.style.minWidth = '0';

          const titleSpan = document.createElement('span');
          titleSpan.textContent = `${t.track_index}. ${t.track_title || ''}`;
          titleWrap.appendChild(titleSpan);

          if (t.status === 'failed' && t.error_message) {
            const errSpan = document.createElement('span');
            errSpan.style.fontSize = '0.72rem';
            errSpan.style.color = 'var(--error-text, var(--text-muted))';
            errSpan.textContent = String(t.error_message);
            titleWrap.appendChild(errSpan);
          }

          const rightControls = document.createElement('div');
          rightControls.style.display = 'flex';
          rightControls.style.alignItems = 'center';
          rightControls.style.gap = '0.4rem';

          const trackStatusText = t.status || 'pending';
          const trackBadge = document.createElement('span');
          trackBadge.className = `status-badge status-${normalizeStatusToken(trackStatusText, 'pending')}`;
          trackBadge.textContent = trackStatusText;
          rightControls.appendChild(trackBadge);

          if (t.status === 'failed') {
            const retryTrackBtn = document.createElement('button');
            retryTrackBtn.type = 'button';
            retryTrackBtn.className = 'btn btn-secondary btn-sm retry-track-btn';
            retryTrackBtn.textContent = 'Retry Track';
            retryTrackBtn.addEventListener('click', () => {
              retrySingleTrack(job.id, t.track_index, retryTrackBtn);
            });
            rightControls.appendChild(retryTrackBtn);
          }

          row.appendChild(titleWrap);
          row.appendChild(rightControls);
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

  async function retrySingleTrack(jobId, trackIndex, btnEl) {
    if (!jobId || trackIndex === undefined || trackIndex === null) return;
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = 'Retrying...';
    }
    try {
      const res = await fetch(
        `/api/v1/jobs/${encodeURIComponent(jobId)}/tracks/${encodeURIComponent(trackIndex)}/retry`,
        { method: 'POST' }
      );
      const json = await res.json();
      if (!res.ok) {
        showLibraryFeedback(json?.detail?.message || `Failed to retry track ${trackIndex}.`, true);
        return;
      }
      closeJobDetailsModal();
      context.currentJobId = jobId;
      setState(States.DOWNLOADING);
      if (elements.dlStatusText) {
        elements.dlStatusText.textContent = `Retrying track #${trackIndex}...`;
      }
      startTrackingJob(jobId, { title: `Track #${trackIndex} Retry`, status: 'downloading' });
      fetchLibraryJobs();
    } catch (err) {
      console.error('Error retrying track:', err);
      showLibraryFeedback('Network error while retrying track.', true);
    } finally {
      if (btnEl && btnEl.isConnected) {
        btnEl.disabled = false;
        btnEl.textContent = 'Retry Track';
      }
    }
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
        showLibraryFeedback(json.detail?.message || 'Failed to retry job.', true);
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
        startTrackingJob(newJob.id, {
          title: newJob.title || 'Retry Download',
          queuePosition: newJob.queue_position || null,
          status: newJob.status || 'queued',
        });
        const prefersReducedMotion =
          window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        window.scrollTo({ top: 0, behavior: prefersReducedMotion ? 'auto' : 'smooth' });
      }
    } catch (err) {
      console.error('Error retrying job:', err);
      showLibraryFeedback('An error occurred while retrying the download job.', true);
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

    // Media type filter
    if (elements.libraryMediaTypeFilter) {
      elements.libraryMediaTypeFilter.addEventListener('change', () => {
        if (libraryState.debouncedSearch) libraryState.debouncedSearch.cancel();
        libraryState.mediaType = elements.libraryMediaTypeFilter.value;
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
    initVideoOptions();
    initArtworkHandlers();
    initMetadataEditorHandlers();
    initInputHandlers();
    bindActionListeners();
    initLibrary();
    initLegalModals();
  });
})();
