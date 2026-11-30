/* Shared zh/en language preference controller. Loaded synchronously in <head>. */
(function () {
  'use strict';

  const STORAGE_KEY = 'seagent_lang';
  const subscribers = new Set();

  function normalize(lang) {
    return typeof lang === 'string' && lang.trim().toLowerCase().startsWith('en') ? 'en' : 'zh';
  }

  function browserLanguage() {
    const browser = typeof navigator === 'undefined' ? null : navigator;
    const preferences = browser?.languages?.length ? browser.languages : [browser?.language];
    return normalize(preferences.find(tag => /^(en|zh)(-|$)/i.test(tag)));
  }

  function readStoredLanguage() {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        const stored = window.localStorage.getItem(STORAGE_KEY);
        if (typeof stored === 'string' && stored.trim()) {
          return normalize(stored);
        }
      }
    } catch (_err) {
      // A restricted browser can still use its own language preference.
    }
    return browserLanguage();
  }

  function writeStoredLanguage(lang) {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        window.localStorage.setItem(STORAGE_KEY, lang);
      }
    } catch (_err) {
      // Ignore persistence failures in restricted storage contexts.
    }
  }

  function applyDocumentLanguage(lang) {
    if (typeof document === 'undefined' || !document.documentElement) return;
    document.documentElement.lang = lang === 'en' ? 'en' : 'zh-CN';
  }

  let currentLanguage = readStoredLanguage();
  applyDocumentLanguage(currentLanguage);

  function notify(lang) {
    subscribers.forEach(fn => {
      try {
        fn(lang);
      } catch (err) {
        if (typeof console !== 'undefined' && typeof console.error === 'function') {
          console.error('SEAgentLanguage subscriber error:', err);
        }
      }
    });
  }

  function get() {
    return currentLanguage;
  }

  function set(lang, options = {}) {
    const nextLanguage = normalize(lang);
    const changed = nextLanguage !== currentLanguage;
    currentLanguage = nextLanguage;
    applyDocumentLanguage(currentLanguage);
    if (options.persist !== false) {
      writeStoredLanguage(currentLanguage);
    }
    if (changed) {
      notify(currentLanguage);
    }
    return currentLanguage;
  }

  function subscribe(fn) {
    if (typeof fn !== 'function') return function () {};
    subscribers.add(fn);
    return function () {
      subscribers.delete(fn);
    };
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('storage', event => {
      if (!event || (event.key !== STORAGE_KEY && event.key !== null)) return;
      const nextValue = event.newValue || browserLanguage();
      set(nextValue, { persist: false });
    });
  }

  if (typeof window !== 'undefined') {
    window.SEAgentLanguage = {
      get,
      set,
      subscribe,
      normalize,
    };
  }
})();
