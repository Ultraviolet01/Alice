// Alice landing page behaviour: chat links, QR code, mobile menu. No build step.
(function () {
  "use strict";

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
})();
