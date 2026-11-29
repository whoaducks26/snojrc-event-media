(() => {
  // ---- Select photos, then download them as a zip (or, for admins, tag them)
  const selectForm = document.getElementById("select-form");
  if (selectForm) {
    const boxes = [...selectForm.querySelectorAll('input[name="files"]')];
    const all = document.getElementById("select-all");
    const buttons = selectForm.querySelectorAll("[data-needs-selection]");
    const count = document.getElementById("sel-count");
    const update = () => {
      const n = boxes.filter((b) => b.checked).length;
      count.textContent = n;
      buttons.forEach((b) => (b.disabled = n === 0));
      all.checked = n === boxes.length;
      all.indeterminate = n > 0 && n < boxes.length;
      boxes.forEach((b) => b.closest(".photo").classList.toggle("selected", b.checked));
    };
    boxes.forEach((b) => b.addEventListener("change", update));
    all.addEventListener("change", () => {
      boxes.forEach((b) => (b.checked = all.checked));
      update();
    });
    update(); // browsers can restore checkbox state when going back
  }

  // ---- Lightbox viewer
  const lb = document.getElementById("lightbox");
  const photos = [...document.querySelectorAll(".photo")];
  if (lb && photos.length) {
    const img = lb.querySelector("img");
    const name = lb.querySelector(".lb-name");
    const tagList = lb.querySelector(".lb-tags");
    const tagForm = lb.querySelector(".lb-tag-form");
    const download = lb.querySelector(".lb-download");
    const del = lb.querySelector(".lb-delete");
    const canEdit = Boolean(lb.dataset.tagsUrl);
    let current = 0;

    const renderTags = () => {
      const tags = JSON.parse(photos[current].dataset.tags || "[]");
      tagList.replaceChildren(
        ...tags.map((tag) => {
          const chip = document.createElement("span");
          chip.className = "chip";
          const link = document.createElement("a");
          link.href = `${lb.dataset.search}?q=${encodeURIComponent(tag)}`;
          link.textContent = tag;
          link.title = `All photos tagged “${tag}”`;
          chip.append(link);
          if (canEdit) {
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "chip-remove";
            remove.textContent = "×";
            remove.title = `Remove “${tag}”`;
            remove.addEventListener("click", () => editTags("remove", tag));
            chip.append(remove);
          }
          return chip;
        })
      );
      if (!tags.length && !canEdit) tagList.textContent = "No tags";
    };

    // Admin: change this photo's tags without leaving the viewer.
    const editTags = async (action, tags) => {
      const photo = photos[current];
      const data = new FormData();
      data.append("csrf", lb.dataset.csrf);
      data.append("action", action);
      data.append("files", photo.dataset.rel);
      data.append("tags", tags);
      const res = await fetch(lb.dataset.tagsUrl, {
        method: "POST",
        body: data,
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (!res.ok) return alert("Could not save tags. Try reloading the page.");
      const updated = (await res.json()).tags[photo.dataset.rel] || [];
      photo.dataset.tags = JSON.stringify(updated);
      const badge = photo.querySelector(".tag-badge");
      if (badge) {
        badge.hidden = !updated.length;
        badge.textContent = `${updated.length} tag${updated.length === 1 ? "" : "s"}`;
      }
      const hiddenTags = JSON.parse(lb.dataset.hiddenTags || "[]").map((t) => t.toLowerCase());
      const hiddenBadge = photo.querySelector(".hidden-badge");
      if (hiddenBadge) hiddenBadge.hidden = !updated.some((t) => hiddenTags.includes(t.toLowerCase()));
      if (photos[current] === photo) renderTags();
    };

    if (tagForm) {
      tagForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const input = tagForm.querySelector("input");
        if (!input.value.trim()) return;
        await editTags("add", input.value);
        input.value = "";
      });
    }

    const show = (i) => {
      current = (i + photos.length) % photos.length;
      const d = photos[current].dataset;
      img.src = d.preview;
      const where = d.folder ? `${d.folder} / ` : "";
      name.textContent = `${where}${d.name} (${current + 1} of ${photos.length})`;
      download.href = d.download;
      if (del) del.action = d.delete;
      renderTags();
      lb.hidden = false;
      document.body.classList.add("no-scroll");
    };
    const close = () => {
      lb.hidden = true;
      img.removeAttribute("src");
      document.body.classList.remove("no-scroll");
    };

    photos.forEach((p, i) => p.querySelector("img").addEventListener("click", () => show(i)));
    lb.querySelector(".lb-prev").addEventListener("click", () => show(current - 1));
    lb.querySelector(".lb-next").addEventListener("click", () => show(current + 1));
    lb.querySelector(".lb-close").addEventListener("click", close);
    const stage = lb.querySelector(".lb-stage");
    lb.addEventListener("click", (e) => { if (e.target === lb || e.target === stage) close(); });
    document.addEventListener("keydown", (e) => {
      if (lb.hidden) return;
      if (e.key === "Escape") close();
      else if (e.target.matches("input")) return; // arrow keys move the cursor while typing a tag
      else if (e.key === "ArrowLeft") show(current - 1);
      else if (e.key === "ArrowRight") show(current + 1);
    });

    let touchX = null; // swipe left/right on phones
    lb.addEventListener("touchstart", (e) => (touchX = e.touches[0].clientX), { passive: true });
    lb.addEventListener("touchend", (e) => {
      if (touchX === null) return;
      const dx = e.changedTouches[0].clientX - touchX;
      if (Math.abs(dx) > 50) show(current + (dx < 0 ? 1 : -1));
      touchX = null;
    });
  }

  // ---- Upload in small batches with a progress bar (avoids huge single requests)
  const uploadForm = document.getElementById("upload-form");
  if (uploadForm) {
    const BATCH = 5;
    const input = uploadForm.querySelector('input[type="file"]');
    const button = uploadForm.querySelector("button");
    const bar = uploadForm.querySelector("progress");
    const status = uploadForm.querySelector(".upload-status");
    const csrf = uploadForm.querySelector('input[name="csrf"]').value;
    const tagsInput = uploadForm.querySelector('input[name="tags"]');

    const sendBatch = (files, onProgress) =>
      new Promise((resolve, reject) => {
        const data = new FormData();
        data.append("csrf", csrf);
        data.append("tags", tagsInput.value);
        files.forEach((f) => data.append("photos", f));
        const xhr = new XMLHttpRequest();
        xhr.open("POST", uploadForm.action);
        xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
        xhr.upload.onprogress = (e) => onProgress(e.loaded);
        xhr.onload = () => {
          let body = {};
          try { body = JSON.parse(xhr.responseText); } catch {}
          if (xhr.status === 200) resolve(body);
          else reject(new Error(body.error || `Upload failed (error ${xhr.status}).`));
        };
        xhr.onerror = () => reject(new Error("Network error — check your connection."));
        xhr.send(data);
      });

    uploadForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const files = [...input.files];
      if (!files.length) return;
      const totalBytes = files.reduce((s, f) => s + f.size, 0) || 1;
      let doneBytes = 0, saved = 0;
      const skipped = [];

      button.disabled = input.disabled = true;
      bar.hidden = false;
      try {
        for (let i = 0; i < files.length; i += BATCH) {
          const batch = files.slice(i, i + BATCH);
          status.textContent = `Uploading ${Math.min(i + BATCH, files.length)} of ${files.length}…`;
          const res = await sendBatch(batch, (loaded) => {
            bar.value = Math.min(1, (doneBytes + loaded) / totalBytes);
          });
          doneBytes += batch.reduce((s, f) => s + f.size, 0);
          saved += res.saved || 0;
          skipped.push(...(res.skipped || []));
        }
      } catch (err) {
        status.textContent = `${err.message} ${saved} uploaded before the error.`;
        button.disabled = input.disabled = false;
        return;
      }

      bar.value = 1;
      if (skipped.length) {
        status.innerHTML = "";
        status.append(`Uploaded ${saved}. Skipped: ${skipped.join(", ")}. `);
        const link = document.createElement("a");
        link.href = location.href;
        link.textContent = "Refresh page";
        status.append(link);
      } else {
        status.textContent = `Uploaded ${saved} photo${saved === 1 ? "" : "s"}.`;
        location.reload();
      }
    });
  }

  // ---- Manage tags: filter the list as you type
  const tagFilter = document.getElementById("tag-filter");
  if (tagFilter) {
    const rows = [...document.querySelectorAll(".tag-row")];
    const none = document.getElementById("tag-filter-empty");
    tagFilter.addEventListener("input", () => {
      const q = tagFilter.value.trim().toLowerCase();
      let shown = 0;
      rows.forEach((row) => {
        row.hidden = !row.dataset.name.includes(q);
        if (!row.hidden) shown++;
      });
      none.hidden = shown > 0;
      // Unfold "Not on any photos yet" when the search matches something inside it.
      document.querySelectorAll(".unused-tags").forEach((d) => {
        if (q) d.open = [...d.querySelectorAll(".tag-row")].some((r) => !r.hidden);
      });
    });
  }
})();
