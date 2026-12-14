// Alice landing page behaviour: chat links, QR code, mobile menu, motion and tabs. No build step.
(function () {
  "use strict";
  window.aliceReady = true;

  var cfg = window.ALICE_LINKS || {};
  var tgUser = String(cfg.telegramUsername || "").replace(/^@/, "").trim();
  var waNumber = String(cfg.whatsappNumber || "").replace(/\D/g, "");

  // Only accept handles and numbers that look real, so a typo can't send people somewhere odd.
  if (!/^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(tgUser)) tgUser = "";
  if (!/^\d{8,15}$/.test(waNumber)) waNumber = "";

  var links = {
    telegram: tgUser ? "https://t.me/" + tgUser : "",
    whatsapp: waNumber ? "https://wa.me/" + waNumber + "?text=" + encodeURIComponent("hi") : "",
  };

  document.querySelectorAll("[data-link]").forEach(function (el) {
    var url = links[el.getAttribute("data-link")];
    if (url) {
      el.href = url;
      el.target = "_blank";
      el.rel = "noopener";
      return;
    }
    // Not set up yet: keep the button but make it clear it isn't live.
    el.removeAttribute("href");
    el.setAttribute("aria-disabled", "true");
    el.title = "Coming soon";
    if (el.classList.contains("btn")) {
      el.classList.add("is-soon");
      var tag = document.createElement("span");
      tag.className = "soon-tag";
      tag.textContent = "Coming soon";
      el.appendChild(tag);
    }
  });

  // QR code for Telegram, shown only when the bot username is set.
  document.querySelectorAll("[data-qr-card]").forEach(function (card) {
    if (!links.telegram || typeof window.qrcode !== "function") {
      card.hidden = true;
      return;
    }
    var qr = window.qrcode(0, "M");
    qr.addData(links.telegram);
    qr.make();
    var box = card.querySelector("[data-qr]");
    if (box) box.innerHTML = qr.createSvgTag({ cellSize: 3, margin: 2, scalable: true });
    var label = card.querySelector("[data-tg-label]");
    if (label) label.textContent = "Opens Alice on Telegram · @" + tgUser;
  });

  // Mobile menu.
  var nav = document.querySelector(".nav");
  var toggle = document.querySelector(".nav-toggle");
  if (nav && toggle) {
    var use = toggle.querySelector("use");
    var setOpen = function (open) {
      nav.classList.toggle("open", open);
      toggle.setAttribute("aria-expanded", String(open));
      toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
      if (use) use.setAttribute("href", open ? "#i-close" : "#i-menu");
    };
    toggle.addEventListener("click", function () {
      setOpen(!nav.classList.contains("open"));
    });
    nav.querySelectorAll(".nav-links a").forEach(function (a) {
      a.addEventListener("click", function () { setOpen(false); });
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") setOpen(false);
    });
  }

  // FAQ: keep one answer open at a time.
  var items = document.querySelectorAll(".faq-list details");
  items.forEach(function (d) {
    d.addEventListener("toggle", function () {
      if (!d.open) return;
      items.forEach(function (o) { if (o !== d) o.open = false; });
    });
  });

  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // "Coming soon" buttons give a small shake so a tap still gets an answer.
  document.querySelectorAll(".btn.is-soon").forEach(function (b) {
    b.addEventListener("click", function () {
      b.classList.remove("nudge");
      void b.offsetWidth; // restart the animation
      b.classList.add("nudge");
    });
    b.addEventListener("animationend", function () { b.classList.remove("nudge"); });
  });

  // Top bar: a stronger shadow once the page scrolls, and the link of the section in view lit up.
  var wrap = document.querySelector(".nav-wrap");
  var onScroll = function () { if (wrap) wrap.classList.toggle("scrolled", window.scrollY > 12); };
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  // Scroll reveal: headings, text, cards and phones rise in as they come into view.
  var revealSel = [
    ".eyebrow", ".display", ".lead", ".body-copy", ".cta-row", ".hero-stage > *", ".diff-row", ".pills",
    ".steps", ".timeline", ".stage", ".daily .feat", ".practice .feat", ".trust-list", ".faq-list details"
  ].join(",");
  var watched = [].slice.call(document.querySelectorAll(revealSel));
  watched.forEach(function (el) {
    el.classList.add("reveal");
    var sibs = el.parentElement ? [].filter.call(el.parentElement.children, function (c) { return c.classList.contains("reveal"); }) : [];
    var i = sibs.indexOf(el);
    if (i > 0) el.style.setProperty("--d", Math.min(i, 6) * 0.08 + "s");
  });
  var animated = watched.concat([].slice.call(document.querySelectorAll(".phone, .float-card.feedback")));
  var navLinks = [].slice.call(document.querySelectorAll(".nav-links a[href^='#']"));
  var sections = navLinks.map(function (a) { return document.querySelector(a.getAttribute("href")); });

  if (reduce || !("IntersectionObserver" in window)) {
    animated.forEach(function (el) { el.classList.add("in"); });
  } else {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) {
          e.target.classList.add("in");
          io.unobserve(e.target);
        }
      });
    }, { threshold: 0.18, rootMargin: "0px 0px -40px 0px" });
    animated.forEach(function (el) { io.observe(el); });
  }
  if ("IntersectionObserver" in window && sections.some(Boolean)) {
    var spy = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        var i = sections.indexOf(e.target);
        if (i > -1) navLinks[i].classList.toggle("is-active", e.isIntersecting);
      });
    }, { rootMargin: "-45% 0px -45% 0px" });
    sections.forEach(function (s) { if (s) spy.observe(s); });
  }

  // How it works: the three steps are tabs. Each one shows its own chat on the phone,
  // and they play through on their own until someone picks one.
  var tabs = [].slice.call(document.querySelectorAll(".steps .step"));
  var scenes = [].slice.call(document.querySelectorAll(".scenes .scene"));
  var stepsBox = document.querySelector(".steps");
  if (tabs.length && scenes.length === tabs.length) {
    var current = tabs.findIndex ? tabs.findIndex(function (t) { return t.classList.contains("active"); }) : 1;
    var timer = null;
    var auto = !reduce;
    var STEP_MS = 5000;
    var show = function (n, focus) {
      current = (n + tabs.length) % tabs.length;
      tabs.forEach(function (t, i) {
        var on = i === current;
        t.classList.toggle("active", on);
        t.setAttribute("aria-selected", String(on));
        t.tabIndex = on ? 0 : -1;
        if (on && focus) t.focus();
      });
      scenes.forEach(function (sc, i) {
        sc.classList.toggle("on", i === current);
        sc.setAttribute("aria-hidden", String(i !== current));
        if (i === current) {
          // replay the bubbles for this scene
          sc.querySelectorAll(".msg").forEach(function (m) { m.style.animation = "none"; void m.offsetWidth; m.style.animation = ""; });
        }
      });
      // restart the progress bar on the active tab
      var bar = tabs[current].querySelector(".step-progress");
      if (bar) { bar.style.display = "none"; void bar.offsetWidth; bar.style.display = ""; }
    };
    var stop = function () {
      auto = false;
      if (timer) clearInterval(timer);
      if (stepsBox) stepsBox.classList.add("paused");
    };
    var start = function () {
      if (!auto || timer) return;
      timer = setInterval(function () { show(current + 1); }, STEP_MS);
    };
    if (stepsBox) stepsBox.style.setProperty("--step-time", STEP_MS / 1000 + "s");
    if (!auto && stepsBox) stepsBox.classList.add("paused");
    tabs.forEach(function (t, i) {
      t.addEventListener("click", function () { stop(); show(i); });
      t.addEventListener("keydown", function (e) {
        var k = e.key;
        if (k === "ArrowDown" || k === "ArrowRight") { e.preventDefault(); stop(); show(current + 1, true); }
        else if (k === "ArrowUp" || k === "ArrowLeft") { e.preventDefault(); stop(); show(current - 1, true); }
        else if (k === "Home") { e.preventDefault(); stop(); show(0, true); }
        else if (k === "End") { e.preventDefault(); stop(); show(tabs.length - 1, true); }
      });
    });
    show(current < 0 ? 0 : current);
    // Only play through while the section is on screen.
    var phoneHow = document.querySelector("#how .phone");
    if (auto && "IntersectionObserver" in window && phoneHow) {
      new IntersectionObserver(function (entries) {
        entries.forEach(function (e) {
          if (e.isIntersecting) start();
          else if (timer) { clearInterval(timer); timer = null; }
        });
      }, { threshold: 0.4 }).observe(phoneHow);
    }
  }

  // Journey: pick Before, During or After to light it up.
  var stages = [].slice.call(document.querySelectorAll(".timeline .stage"));
  stages.forEach(function (st) {
    var pick = function () {
      stages.forEach(function (o) { o.classList.toggle("current", o === st); o.setAttribute("aria-current", String(o === st)); });
    };
    st.addEventListener("click", pick);
    st.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); }
    });
  });
})();

// Fade page content out under the floating nav once the page has been scrolled.
(function () {
  const update = () => document.body.classList.toggle('scrolled', window.scrollY > 24);
  window.addEventListener('scroll', update, { passive: true });
  update();
})();
