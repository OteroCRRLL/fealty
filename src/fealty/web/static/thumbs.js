// Sharper video thumbnails on high-density screens (phones).
// Fealty stores YouTube's 320x180 thumbnail. When a thumbnail scrolls into view and the screen needs
// more pixels, this swaps in a bigger size from the same place. Not every video has every size
// (measured on 40 videos: 480 px 100%, 640 px 97.5%, 1280 px 85%), and a missing one comes back as a
// 120x90 grey image, so each candidate is checked before it's shown, falling back to the next one.
(() => {
  "use strict";
  const BASE_WIDTH = 320; // mqdefault, what Fealty stores
  const MISSING_WIDTH = 120; // YouTube's "no such size" placeholder
  const SIZES = [ // biggest first; hqdefault always exists
    { name: "hq720", width: 1280 },
    { name: "sddefault", width: 640 },
    { name: "hqdefault", width: 480 },
  ];
  const PATTERN = /^(https:\/\/i\.ytimg\.com\/vi\/[\w-]+\/)mqdefault\.jpg$/;

  const candidates = (needed) => {
    // The smallest size that is enough, then smaller ones as fallbacks.
    const enough = SIZES.filter((s) => s.width >= needed);
    const start = enough.length ? SIZES.indexOf(enough[enough.length - 1]) : 0;
    return SIZES.slice(start);
  };

  const upgrade = (img) => {
    const match = PATTERN.exec(img.getAttribute("src") || "");
    if (!match) return;
    const needed = img.clientWidth * (window.devicePixelRatio || 1);
    if (needed <= BASE_WIDTH) return;
    const tryNext = (list) => {
      if (!list.length) return;
      const probe = new Image();
      probe.referrerPolicy = "no-referrer";
      probe.onload = () => {
        if (probe.naturalWidth > MISSING_WIDTH) img.src = probe.src;
        else tryNext(list.slice(1));
      };
      probe.onerror = () => tryNext(list.slice(1));
      probe.src = match[1] + list[0].name + ".jpg";
    };
    tryNext(candidates(needed));
  };

  const seen = new WeakSet();
  const visible = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      visible.unobserve(entry.target);
      upgrade(entry.target);
    }
  }, { rootMargin: "200px" });

  const watch = (root) => {
    for (const img of root.querySelectorAll('img[src*="i.ytimg.com/vi/"]')) {
      if (seen.has(img)) continue;
      seen.add(img);
      visible.observe(img);
    }
  };

  watch(document);
  // The feed and its cards are loaded after the page: watch those too.
  new MutationObserver(() => watch(document)).observe(document.body, { childList: true, subtree: true });
})();
