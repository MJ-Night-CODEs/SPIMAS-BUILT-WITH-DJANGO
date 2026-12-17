"use strict";

(() => {
  const toastNode = document.getElementById("snackbar");
  let toastTimer;
  function toast(message) {
    if (!toastNode) return;
    toastNode.textContent = message;
    toastNode.classList.add("is-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toastNode.classList.remove("is-visible"), 4000);
  }

  const search = document.getElementById("report-search");
  const status = document.getElementById("status-filter");
  const rows = [...document.querySelectorAll(".report-row")];
  const count = document.getElementById("report-count");
  const empty = document.getElementById("no-filter-results");
  function filterReports() {
    const query = (search?.value || "").trim().toLocaleLowerCase();
    const state = status?.value || "";
    let visible = 0;
    rows.forEach((row) => {
      const matches = (!query || row.dataset.search.includes(query)) && (!state || row.dataset.status === state);
      row.hidden = !matches;
      if (matches) visible += 1;
    });
    if (count) count.textContent = `${visible} report${visible === 1 ? "" : "s"}`;
    if (empty) empty.hidden = visible !== 0;
  }
  search?.addEventListener("input", filterReports);
  status?.addEventListener("change", filterReports);
  if (rows.length) filterReports();

  // Photo preview. Large photos are resized in the browser before upload.
  const photoInput = document.querySelector('input[type="file"][name="photo"]');
  if (photoInput) {
    const label = document.getElementById("photo-label");
    const emptyText = label.textContent;
    const preview = new Image();
    preview.alt = "Selected photo";
    const resize = async (file) => {
      const bitmap = await createImageBitmap(file);
      const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
      return blob && blob.size < file.size ? new File([blob], file.name.replace(/\.\w+$/, "") + ".jpg", { type: "image/jpeg" }) : file;
    };
    const clear = (reason) => { photoInput.value = ""; preview.remove(); label.textContent = emptyText; if (reason) toast(reason); };
    photoInput.addEventListener("change", async () => {
      let file = photoInput.files[0];
      if (!file) { clear(); return; }
      if (!file.type.startsWith("image/")) { clear("Choose an image file."); return; }
      if (file.size > 500 * 1024) {
        try {
          const smaller = await resize(file);
          if (photoInput.files[0] !== file) return; // Another photo was chosen meanwhile.
          const transfer = new DataTransfer();
          transfer.items.add(smaller);
          photoInput.files = transfer.files;
          file = smaller;
        } catch (_error) { /* Keep the original photo. */ }
      }
      if (file.size > 5 * 1024 * 1024) { clear("Images must be 5 MB or smaller."); return; }
      URL.revokeObjectURL(preview.src);
      preview.src = URL.createObjectURL(file);
      label.textContent = file.name;
      label.before(preview);
    });
  }

  // Keep an unfinished report in this tab. It is never submitted without pressing Submit.
  const reportForm = document.querySelector("form[data-offline-draft]");
  if (reportForm) {
    const draftKey = "spimas-report-draft-v2";
    const fields = ["category", "severity", "district", "description"];
    const saveDraft = () => {
      const data = new FormData(reportForm);
      sessionStorage.setItem(draftKey, JSON.stringify(Object.fromEntries(fields.map((name) => [name, data.get(name) || ""]))));
    };
    try {
      const draft = JSON.parse(sessionStorage.getItem(draftKey) || "{}");
      fields.forEach((name) => {
        const control = reportForm.elements[name];
        if (draft[name] && !control.value) control.value = draft[name];
      });
    } catch (_error) { sessionStorage.removeItem(draftKey); }
    reportForm.addEventListener("input", saveDraft);
    reportForm.addEventListener("submit", (event) => {
      if (!navigator.onLine) { event.preventDefault(); saveDraft(); toast("You’re offline. Your draft is saved in this tab."); return; }
      sessionStorage.removeItem(draftKey);
    });
    window.addEventListener("online", () => toast("You’re back online. Press Submit when the report is ready."));
  }

  document.querySelectorAll("[data-sector-district]").forEach((districtSelect) => {
    const sectorSelect = document.getElementById(districtSelect.dataset.sectorDistrict);
    if (!sectorSelect) return;
    const emptyLabel = sectorSelect.options[0]?.textContent || "Select a sector";
    const loadSectors = async () => {
      const previousValue = sectorSelect.value;
      sectorSelect.disabled = true;
      sectorSelect.replaceChildren(new Option(districtSelect.value ? "Loading sectors…" : "Select a district first", ""));
      if (!districtSelect.value) { sectorSelect.disabled = false; return; }
      try {
        const url = new URL(districtSelect.dataset.sectorUrl, window.location.origin);
        url.searchParams.set("district", districtSelect.value);
        const response = await fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" });
        if (!response.ok) throw new Error("Sector list unavailable");
        const { sectors } = await response.json();
        sectorSelect.replaceChildren(new Option(emptyLabel, ""));
        sectors.forEach((sector) => sectorSelect.add(new Option(sector.name, sector.id)));
        if (sectors.some((sector) => String(sector.id) === previousValue)) sectorSelect.value = previousValue;
        if (!sectors.length) sectorSelect.replaceChildren(new Option("No sectors have been added for this district", ""));
      } catch (_error) {
        sectorSelect.replaceChildren(new Option("Could not load sectors. Please retry.", ""));
        toast("Could not load sectors for that district.");
      } finally { sectorSelect.disabled = false; }
    };
    districtSelect.addEventListener("change", loadSectors);
    if (districtSelect.value) loadSectors();
  });

  // Ignore a second click while the first request is still running.
  document.querySelectorAll("form[data-submit-once]").forEach((form) => {
    const button = form.querySelector("button");
    const label = button.textContent;
    form.addEventListener("submit", (event) => {
      if (event.defaultPrevented) return;
      if (form.dataset.submitting) { event.preventDefault(); return; }
      form.dataset.submitting = "true";
      button.disabled = true;
      button.textContent = form.dataset.submitOnce;
    });
    window.addEventListener("pageshow", (event) => {
      if (!event.persisted) return; // Only when the Back button restores the old page.
      delete form.dataset.submitting;
      button.disabled = false;
      button.textContent = label;
    });
  });

  // Display only: the server decides when a code has expired or may be sent again.
  function countdown(seconds, onTick) {
    const end = Date.now() + seconds * 1000;
    const tick = () => {
      const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
      onTick(left);
      if (!left) window.clearInterval(timer);
    };
    const timer = window.setInterval(tick, 1000);
    tick();
  }

  const expiry = document.querySelector("[data-expires-in]");
  if (expiry) countdown(Number(expiry.dataset.expiresIn), (left) => {
    expiry.classList.toggle("is-expired", left === 0);
    expiry.textContent = left
      ? `This code expires in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`
      : "This code has expired. Press Resend code to get a new one.";
  });

  const resend = document.querySelector("[data-resend-in]");
  if (resend && Number(resend.dataset.resendIn) > 0) countdown(Number(resend.dataset.resendIn), (left) => {
    if (resend.form.dataset.submitting) return;
    resend.disabled = left > 0;
    resend.textContent = left ? `Resend code in ${left}s` : "Resend code";
  });

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      if (document.body.dataset.debug === "true") {
        navigator.serviceWorker.getRegistrations().then((registrations) => registrations.forEach((registration) => registration.unregister()));
        if (window.caches) caches.keys().then((keys) => keys.forEach((key) => caches.delete(key)));
      } else {
        navigator.serviceWorker.register("/serviceworker.js").catch(() => {});
      }
    });
  }
})();
