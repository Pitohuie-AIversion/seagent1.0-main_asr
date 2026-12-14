/* Shared light/dark theme controller. Loaded synchronously in <head> to prevent FOUC. */
(function () {
  'use strict';

  const STORAGE_KEY = 'seagent_theme';
  const COPY = {
    zh: {
      light: {
        label: '黑夜',
        ariaLabel: '切换到黑夜模式',
        icon: 'moon',
        pressed: 'false',
      },
      dark: {
        label: '白天',
        ariaLabel: '切换到白天模式',
        icon: 'sun',
        pressed: 'true',
      },
    },
    en: {
      light: {
        label: 'Dark',
        ariaLabel: 'Switch to dark mode',
        icon: 'moon',
        pressed: 'false',
      },
      dark: {
        label: 'Light',
        ariaLabel: 'Switch to light mode',
        icon: 'sun',
        pressed: 'true',
      },
    },
  };

  function normalizeTheme(value) {
    return typeof value === 'string' && value.trim().toLowerCase() === 'dark' ? 'dark' : 'light';
  }

  function normalizeLanguage(lang) {
    return typeof lang === 'string' && lang.trim().toLowerCase().startsWith('en') ? 'en' : 'zh';
  }

  function readStoredTheme() {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        const stored = window.localStorage.getItem(STORAGE_KEY);
        if (stored === 'dark' || stored === 'light') {
          return stored;
        }
      }
    } catch (_err) {
      // Fall back to default light theme when storage is unavailable or restricted.
    }
    return 'light';
  }

  function writeStoredTheme(theme) {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        window.localStorage.setItem(STORAGE_KEY, theme);
      }
    } catch (_err) {
      // Ignore persistence failures in restricted storage contexts.
    }
  }

  function applyDocumentTheme(theme) {
    if (typeof document === 'undefined') return;
    if (document.documentElement) {
      document.documentElement.dataset.theme = theme;
    }
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) {
      meta.setAttribute('content', theme);
    }
  }

  let currentTheme = readStoredTheme();
  let currentLanguage = normalizeLanguage(
    typeof document !== 'undefined' && document.documentElement ? document.documentElement.lang : 'zh'
  );
  const boundButtons = typeof WeakSet === 'function' ? new WeakSet() : null;

  // Apply persisted preference immediately before stylesheets/body paint.
  applyDocumentTheme(currentTheme);

  function updateButton(button) {
    if (!button) return;
    const langCopy = COPY[currentLanguage] || COPY.zh;
    const state = langCopy[currentTheme] || langCopy.light;
    button.dataset.icon = state.icon;
    button.setAttribute('aria-pressed', state.pressed);
    button.setAttribute('aria-label', state.ariaLabel);
    button.textContent = state.label;
  }

  function updateAllButtons() {
    if (typeof document === 'undefined') return;
    document.querySelectorAll('[data-theme-toggle]').forEach(updateButton);
  }

  function dispatchThemeChange(theme) {
    if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    try {
      const CustomEventCtor =
        typeof window.CustomEvent === 'function'
          ? window.CustomEvent
          : typeof CustomEvent === 'function'
            ? CustomEvent
            : null;
      if (CustomEventCtor) {
        window.dispatchEvent(new CustomEventCtor('seagent-theme-change', { detail: { theme } }));
      }
    } catch (_err) {
      // Guard against environments without CustomEvent support.
    }
  }

  function getTheme() {
    return currentTheme;
  }

  function setTheme(theme, options = {}) {
    const nextTheme = normalizeTheme(theme);
    const changed = nextTheme !== currentTheme;
    currentTheme = nextTheme;
    applyDocumentTheme(currentTheme);
    if (options.persist !== false) {
      writeStoredTheme(currentTheme);
    }
    updateAllButtons();
    if (changed) {
      dispatchThemeChange(currentTheme);
    }
    return currentTheme;
  }

  function toggleTheme() {
    return setTheme(currentTheme === 'dark' ? 'light' : 'dark');
  }

  function applyLanguage(lang) {
    currentLanguage = normalizeLanguage(lang);
    updateAllButtons();
    return currentLanguage;
  }

  function bindToggleButtons() {
    applyDocumentTheme(currentTheme);
    if (typeof document === 'undefined') return;
    document.querySelectorAll('[data-theme-toggle]').forEach(button => {
      if (boundButtons) {
        if (!boundButtons.has(button)) {
          boundButtons.add(button);
          button.addEventListener('click', toggleTheme);
        }
      } else if (!button.__seagentThemeBound) {
        button.__seagentThemeBound = true;
        button.addEventListener('click', toggleTheme);
      }
      updateButton(button);
    });
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('storage', event => {
      if (!event || (event.key !== STORAGE_KEY && event.key !== null)) return;
      const nextValue = event.key === null ? 'light' : event.newValue;
      setTheme(nextValue, { persist: false });
    });
  }

  if (typeof window !== 'undefined') {
    window.SEAgentTheme = {
      getTheme,
      setTheme,
      toggleTheme,
      applyLanguage,
    };
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', bindToggleButtons, { once: true });
    } else {
      bindToggleButtons();
    }
  }
})();
