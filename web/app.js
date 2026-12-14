"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const state = { token: "", projects: [], current: null, dirty: false, busy: 0, health: null, job: null, customDurations: false, pollTimer: null, toastTimer: null, outputs: new Map(), appliedJobs: new Set() };
  const allowedExtensions = /\.(png|jpe?g|webp|mp4|mov|mkv|webm|wav|mp3|m4a|aac|flac|ogg)$/i;
  const terminalStates = new Set(["done", "error", "cancelled"]);
  const kindLabels = { image: "Gambar", video: "Video", audio: "Audio" };

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  function formatSeconds(value) {
    const n = Number(value) || 0;
    return new Intl.NumberFormat("id-ID", { maximumFractionDigits: 2 }).format(n);
  }

  function effectiveDuration() {
    return (state.current?.shots || []).reduce((sum, shot) => sum + (Number(shot.duration) || 0), 0);
  }

  function isAIProject() {
    return state.current?.mode === "ai";
  }

  function generationOptions() {
    return state.current?.generation_settings || { frames: 17, steps: 10 };
  }

  function voiceOptions() {
    return state.current?.voiceover || { enabled: false, voice_id: "" };
  }

  function scenePromptsFromText(value) {
    return String(value || "").split(/\r?\n\s*\r?\n/).map((part) => part.trim()).filter(Boolean);
  }

  function currentOutput() {
    return state.current && (state.outputs.get(state.current.id) || state.current.last_render);
  }

  function isRunning() {
    return state.job && !terminalStates.has(state.job.state);
  }

  function localGet(key) {
    try { return window.localStorage.getItem(key); } catch (_) { return null; }
  }

  function localSet(key, value) {
    try { window.localStorage.setItem(key, value); } catch (_) { /* Storage may be disabled. */ }
  }

  function safeLocalURL(value) {
    if (!value || typeof value !== "string") return null;
    try {
      const url = new URL(value, window.location.href);
      return url.origin === window.location.origin && ["http:", "https:"].includes(url.protocol) ? url.href : null;
    } catch (_) { return null; }
  }

  function assetURL(asset) {
    return "/api/projects/" + encodeURIComponent(state.current.id) + "/assets/" + encodeURIComponent(asset.id);
  }

  function projectURL(suffix = "") {
    if (!state.current) throw new Error("Pilih atau buat proyek terlebih dahulu.");
    return "/api/projects/" + encodeURIComponent(state.current.id) + suffix;
  }

  async function api(url, method = "GET", body, raw = false) {
    const headers = {};
    if (method !== "GET") headers["X-Studio-Token"] = state.token;
    if (body !== undefined) headers["Content-Type"] = raw ? "application/octet-stream" : "application/json";
    let response;
    try {
      response = await fetch(url, { method, headers, body: body === undefined ? undefined : raw ? body : JSON.stringify(body), cache: "no-store", credentials: "same-origin" });
    } catch (_) {
      setConnection(false);
      throw new Error("Studio lokal tidak dapat dihubungi. Pastikan jendela aplikasi masih berjalan, lalu muat ulang halaman ini.");
    }
    let result;
    try { result = await response.json(); } catch (_) {
      throw new Error("Respons aplikasi tidak dapat dibaca. Coba muat ulang halaman.");
    }
    if (!response.ok) {
      const message = typeof result.error === "string" ? result.error : result.error?.message || result.message || "Permintaan belum dapat diproses.";
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    setConnection(true);
    return result;
  }

  function setConnection(connected) {
    const pill = $("connectionStatus");
    pill.classList.toggle("offline", !connected);
    pill.lastElementChild.textContent = connected ? "Studio terhubung" : "Koneksi terputus";
  }

  function toast(message, error = false) {
    clearTimeout(state.toastTimer);
    $("toast").textContent = message;
    $("toast").classList.toggle("error", error);
    $("toast").hidden = false;
    state.toastTimer = setTimeout(() => { $("toast").hidden = true; }, error ? 8500 : 4500);
  }

  function showError(message, target = "renderError") {
    $(target).textContent = message;
    $(target).hidden = false;
  }

  async function busy(task) {
    state.busy += 1;
    syncControls();
    try { return await task(); }
    finally { state.busy -= 1; syncControls(); }
  }

  function upsert(project) {
    const i = state.projects.findIndex((p) => p.id === project.id);
    if (i < 0) state.projects.unshift(project);
    else state.projects[i] = project;
    state.projects.sort((a, b) => String(b.updated_at || b.created_at || "").localeCompare(String(a.updated_at || a.created_at || "")));
  }

  function markDirty() {
    state.dirty = true;
    $("saveState").textContent = "Belum disimpan";
    $("saveState").classList.add("dirty");
    if (!$("resultActions").hidden) $("outputNote").textContent = isAIProject()
      ? "Ada perubahan proyek. Generate lagi untuk prompt baru, atau ekspor susunan untuk menerapkan teks/audio/durasi."
      : "Ada perubahan proyek. Ekspor susunan lagi untuk memperbarui hasil.";
    syncControls();
  }

  function markSaved() {
    state.dirty = false;
    $("saveState").textContent = "Tersimpan";
    $("saveState").classList.remove("dirty");
  }

  function validateDraft() {
    const p = state.current;
    if (!p) throw new Error("Buat proyek terlebih dahulu.");
    if (!String(p.title || "").trim()) throw new Error("Isi nama proyek terlebih dahulu.");
    if (!["16:9", "9:16"].includes(p.aspect)) throw new Error("Pilih format video yang tersedia.");
    if (!p.shots?.length) throw new Error("Proyek belum memiliki susunan shot.");
    if (p.shots.some((s) => !Number.isFinite(Number(s.duration)) || Number(s.duration) < 0.5)) throw new Error("Setiap shot memerlukan durasi minimal 0,5 detik.");
    if (effectiveDuration() > 30.01) throw new Error("Susunan mendukung total durasi maksimal 30 detik. Kurangi durasi shot.");
    if (String(p.narration_text || "").length > 1200) throw new Error("Naskah narasi maksimal 1.200 karakter.");
    if (isAIProject()) {
      const options = generationOptions();
      if (![17, 49, 81].includes(options.frames) || ![10, 20, 30].includes(options.steps)) throw new Error("Pilih panjang klip dan langkah generasi yang tersedia.");
      const target = Number(p.target_duration_seconds ?? 10);
      if (!Number.isInteger(target) || target < 10 || target > 30) throw new Error("Target video lengkap harus 10–30 detik, dalam detik bulat.");
      const prompts = p.scene_prompts || [];
      if (prompts.length > 10 || prompts.some((prompt) => typeof prompt !== "string" || prompt.length > 1500)) throw new Error("Gunakan maksimal 10 prompt adegan, masing-masing maksimal 1.500 karakter.");
    }
  }

  async function saveCurrent() {
    if (!state.current || !state.dirty) return state.current;
    validateDraft();
    $("saveState").textContent = "Menyimpan…";
    const p = state.current;
    const payload = { title: p.title.trim(), prompt: p.prompt || "", aspect: p.aspect, duration_seconds: Number(effectiveDuration().toFixed(6)), shots: p.shots.map((s) => ({ id: s.id, duration: Number(s.duration), caption: s.caption || "", asset_id: s.asset_id || null })), audio_asset_id: p.audio_asset_id || null, narration_text: p.narration_text || "", voiceover: voiceOptions() };
    if (isAIProject()) Object.assign(payload, { generation_settings: generationOptions(), target_duration_seconds: Number(p.target_duration_seconds ?? 10), scene_prompts: p.scene_prompts || [] });
    try {
      const result = await api(projectURL(), "PUT", payload);
      state.current = result.project;
      upsert(result.project);
      markSaved();
      renderAssets();
      renderShots();
      showVoiceOutput(result.project.last_voiceover);
      updateDuration();
      $("projectDuration").value = Number(effectiveDuration().toFixed(2));
      renderProjects();
      $("breadcrumb").textContent = result.project.title;
      return result.project;
    } catch (error) {
      $("saveState").textContent = "Belum tersimpan";
      throw error;
    }
  }

  function renderProjects() {
    $("projectCount").textContent = String(state.projects.length);
    $("projectList").replaceChildren();
    if (!state.projects.length) {
      $("projectList").append(element("p", "muted small sidebar-empty", "Belum ada proyek."));
      return;
    }
    for (const project of state.projects) {
      const button = $("projectItemTemplate").content.firstElementChild.cloneNode(true);
      button.querySelector("strong").textContent = project.title || "Proyek tanpa nama";
      button.querySelector("small").textContent = (project.mode === "ai" ? "AI" : (project.aspect || "16:9")) + " · " + formatSeconds(project.duration_seconds) + " detik";
      button.title = project.title || "Buka proyek";
      const active = project.id === state.current?.id;
      button.classList.toggle("active", active);
      if (active) button.setAttribute("aria-current", "page");
      button.disabled = Boolean(state.busy || isRunning());
      button.addEventListener("click", () => switchProject(project.id));
      $("projectList").append(button);
    }
  }

  async function switchProject(id) {
    if (id === state.current?.id || isRunning() || state.busy) return;
    try {
      await busy(async () => {
        await saveCurrent();
        const result = await api("/api/projects/" + encodeURIComponent(id));
        selectProject(result.project);
      });
    } catch (error) { toast(error.message, true); }
  }

  function selectProject(project) {
    state.current = project;
    state.job = null;
    state.customDurations = new Set((project.shots || []).map((s) => Number(s.duration).toFixed(2))).size > 1;
    clearTimeout(state.pollTimer);
    localSet("studio-video-last-project", project.id);
    upsert(project);
    markSaved();
    $("assemblySettings").open = project.mode !== "ai";
    renderProjects();
    renderCurrent();
    $("fatalError").hidden = true;
    restoreSavedJob();
  }

  async function restoreSavedJob() {
    const projectId = state.current?.id;
    const jobId = projectId && localGet("studio-video-job-" + projectId);
    if (!jobId) return;
    try {
      await busy(async () => {
        const result = await api("/api/jobs/" + encodeURIComponent(jobId));
        if (state.current?.id !== projectId) return;
        state.job = result.job;
        renderJob();
        if (isRunning()) pollJob();
      });
    } catch (error) {
      if (error.status === 404) localSet("studio-video-job-" + projectId, "");
      else toast("Status proses sebelumnya belum dapat diperiksa. " + error.message, true);
    }
  }

  function renderCurrent() {
    const p = state.current;
    $("emptyState").hidden = Boolean(p);
    $("projectWorkspace").hidden = !p;
    if (!p) return;
    $("breadcrumb").textContent = p.title || "Proyek video";
    $("projectTitle").value = p.title || "";
    $("projectPrompt").value = p.prompt || "";
    $("projectAspect").value = p.aspect || "16:9";
    $("projectDuration").value = Number(effectiveDuration().toFixed(2));
    $("generationFrames").value = String(generationOptions().frames);
    $("generationSteps").value = String(generationOptions().steps);
    $("targetDuration").value = Number(p.target_duration_seconds ?? 10);
    $("scenePrompts").value = (p.scene_prompts || []).join("\n\n");
    $("narrationText").value = p.narration_text || "";
    $("voiceEnabled").checked = Boolean(voiceOptions().enabled);
    $("generationPanel").hidden = !isAIProject();
    $("briefHeading").textContent = isAIProject() ? "Prompt & proyek AI" : "Brief & format";
    $("briefNote").textContent = isAIProject()
      ? "Tulis visual dan gerakan yang ingin dibuat. Prompt utama dipakai untuk klip uji, serta untuk video lengkap jika prompt per adegan belum diisi."
      : "Brief menjadi catatan proyek. Visual berasal dari aset yang kamu masukkan.";
    $("assemblyNote").textContent = isAIProject()
      ? "Pengaturan ini untuk mengedit susunan aset yang sudah ada. Memperpanjang shot dapat mengulang klip. Gunakan Buat video lengkap untuk menghasilkan beberapa klip sesuai target."
      : "Atur durasi setiap shot, lalu ekspor susunannya. Klip yang lebih pendek daripada durasi shot akan diulang.";
    $("shotNote").textContent = p.narration_cues?.length ? "Subtitle narasi mengikuti waktu tiap frasa. Jika kamu mengisi teks shot, ekspor susunan memakai teks shot tersebut sebagai penggantinya." : "Pilih visual, durasi, dan teks yang akan tampil pada setiap bagian video.";
    $("renderSettings").textContent = "Ekspor susunan · " + (p.render_short_edge || 540) + "p · " + (p.fps || 24) + " fps";
    $("previewHint").textContent = isAIProject() ? "Tulis prompt, lalu buat klip uji atau video lengkap." : "Susun aset, lalu klik Ekspor susunan.";
    $("renderError").hidden = true;
    $("jobPanel").hidden = true;
    $("jobWarnings").hidden = true;
    renderAssets();
    renderShots();
    renderVoiceChoices();
    showVoiceOutput(p.last_voiceover);
    updateDuration();
    showOutput(state.outputs.get(p.id) || p.last_render || { output_url: p.output_url, subtitles_url: p.subtitles_url });
    syncControls();
  }

  function mediaPreview(asset, className = "") {
    if (asset.kind === "image") {
      const image = element("img", className);
      image.src = assetURL(asset);
      image.alt = asset.file_name || "Aset gambar";
      image.loading = "lazy";
      return image;
    }
    if (asset.kind === "video") {
      const video = element("video", className);
      video.src = assetURL(asset);
      video.muted = true;
      video.playsInline = true;
      video.preload = "metadata";
      video.setAttribute("aria-label", asset.file_name || "Aset video");
      return video;
    }
    return element("span", "audio-symbol", "♫");
  }

  function option(value, text) {
    const node = element("option", "", text);
    node.value = value;
    return node;
  }

  function renderAssets() {
    const assets = state.current.assets || [];
    $("assetCount").textContent = assets.length + " aset";
    $("assetGallery").replaceChildren();
    $("assetEmptyHint").hidden = assets.length > 0;
    $("audioSelect").replaceChildren(option("", "Tanpa audio"));
    for (const asset of assets) {
      const card = $("assetTemplate").content.firstElementChild.cloneNode(true);
      card.querySelector(".asset-thumb").append(mediaPreview(asset));
      card.querySelector("strong").textContent = asset.file_name || asset.id;
      card.querySelector("strong").title = asset.file_name || asset.id;
      card.querySelector(".asset-card-info span").textContent = kindLabels[asset.kind] || "Aset";
      $("assetGallery").append(card);
      if (asset.kind === "audio") $("audioSelect").append(option(asset.id, asset.file_name || asset.id));
    }
    $("audioSelect").value = state.current.audio_asset_id || "";
  }

  function renderShots() {
    const p = state.current;
    $("shotList").replaceChildren();
    const visuals = (p.assets || []).filter((a) => ["image", "video"].includes(a.kind));
    p.shots.forEach((shot, index) => {
      const card = $("shotTemplate").content.firstElementChild.cloneNode(true);
      card.querySelector(".shot-index").textContent = "SHOT " + String(index + 1).padStart(2, "0");
      const visual = card.querySelector(".shot-asset");
      const duration = card.querySelector(".shot-duration");
      const caption = card.querySelector(".shot-caption");
      visual.id = "shot-visual-" + index;
      duration.id = "shot-duration-" + index;
      caption.id = "shot-caption-" + index;
      card.querySelector(".visual-label").htmlFor = visual.id;
      card.querySelector(".duration-label").htmlFor = duration.id;
      card.querySelector(".caption-label").htmlFor = caption.id;
      for (const asset of visuals) visual.append(option(asset.id, asset.file_name || asset.id));
      visual.value = shot.asset_id || "";
      duration.value = Number(shot.duration);
      caption.value = shot.caption || "";
      const selected = visuals.find((a) => a.id === shot.asset_id);
      if (selected) card.querySelector(".shot-thumbnail").replaceChildren(mediaPreview(selected));
      visual.addEventListener("change", () => {
        shot.asset_id = visual.value || null;
        const asset = visuals.find((a) => a.id === shot.asset_id);
        card.querySelector(".shot-thumbnail").replaceChildren(asset ? mediaPreview(asset) : element("span", "", "＋"));
        markDirty();
      });
      duration.addEventListener("input", () => {
        shot.duration = Number(duration.value);
        state.customDurations = true;
        state.current.duration_seconds = effectiveDuration();
        $("projectDuration").value = Number(effectiveDuration().toFixed(2));
        updateDuration();
        markDirty();
      });
      caption.addEventListener("input", () => { shot.caption = caption.value; markDirty(); });
      $("shotList").append(card);
    });
  }

  function updateDuration() {
    if (!state.current) return;
    const total = effectiveDuration();
    $("shotTotal").textContent = formatSeconds(total) + " detik total";
    showPreviewMetadata(currentOutput());
    let cursor = 0;
    $("shotList").querySelectorAll(".shot-timecode").forEach((node, index) => {
      const next = cursor + (Number(state.current.shots[index].duration) || 0);
      node.textContent = formatSeconds(cursor) + " — " + formatSeconds(next) + " dtk";
      cursor = next;
    });
  }

  function distributeDuration(explicit = false) {
    if (!state.current) return;
    const target = Number($("projectDuration").value);
    const count = state.current.shots.length;
    const minimum = Math.max(.5, count * .5);
    if (!Number.isFinite(target) || target < minimum || target > 30) {
      toast("Pilih durasi susunan antara " + formatSeconds(minimum) + " dan 30 detik; setiap shot minimal 0,5 detik.", true);
      return;
    }
    if (state.customDurations && !explicit) {
      toast("Durasi shot sudah diatur manual. Klik Bagi rata untuk menerapkan target baru.");
      return;
    }
    const each = Math.round(target / count * 1000) / 1000;
    state.current.shots.forEach((shot, i) => { shot.duration = i === count - 1 ? Number((target - each * (count - 1)).toFixed(3)) : each; });
    state.current.duration_seconds = target;
    state.customDurations = false;
    renderShots();
    updateDuration();
    markDirty();
  }

  function syncControls() {
    const locked = Boolean(state.busy || isRunning());
    document.body.classList.toggle("busy", state.busy > 0);
    for (const id of ["newProjectButton", "demoButton", "emptyNewButton", "emptyDemoButton", "saveButton", "dropZone", "fileInput", "distributeButton", "projectTitle", "projectPrompt", "projectAspect", "projectDuration", "audioSelect", "generationFrames", "generationSteps", "targetDuration", "scenePrompts", "voiceEnabled", "narrationText", "voiceSelect"]) $(id).disabled = locked;
    $("shotList").querySelectorAll("input,select,textarea").forEach((input) => { input.disabled = locked; });
    $("projectList").querySelectorAll("button").forEach((button) => { button.disabled = locked; });
    $("cancelButton").disabled = !isRunning() || state.job?.cancel_requested;
    const p = state.current;
    let ready = Boolean(p);
    let message = "Lengkapi visual setiap shot untuk mulai.";
    if (p) {
      const visuals = new Set((p.assets || []).filter((a) => ["image", "video"].includes(a.kind)).map((a) => a.id));
      const missing = (p.shots || []).filter((s) => !visuals.has(s.asset_id)).length;
      if (missing) {
        ready = false;
        message = isAIProject()
          ? "Generate klip dari prompt terlebih dahulu. Setelah itu, kamu bisa menambahkan teks/audio dan mengekspor susunan."
          : "Pilih visual untuk " + missing + " shot yang belum terisi.";
      } else { message = "Semua visual terisi. Ekspor susunan untuk menerapkan pilihan teks, audio, dan durasi."; }
      if (effectiveDuration() > 30.01 || (p.shots || []).some((s) => !Number.isFinite(Number(s.duration)) || Number(s.duration) < .5)) { ready = false; message = "Periksa durasi: minimal 0,5 detik per shot, maksimal 30 detik total."; }
      if (state.health && (!state.health.capabilities?.ffmpeg || !state.health.capabilities?.ffprobe)) { ready = false; message = "Lengkapi FFmpeg dan FFprobe sesuai laporan pemeriksaan."; }
      if (isRunning()) message = state.job.type === "generation" ? "WanGP sedang membuat klip. Tunggu hingga proses selesai." : state.job.type === "voiceover" ? "Suara Windows sedang membuat narasi." : state.job.type === "production" ? "Pembuatan video lengkap sedang berjalan. Klip diproses satu per satu." : "Ekspor susunan sedang berjalan. Tunggu hingga proses selesai.";
    }
    $("renderReadiness").textContent = message;
    $("renderReadiness").classList.toggle("ready", ready && !isRunning());
    $("renderButton").disabled = locked || !ready;
    $("generateButton").disabled = locked || !isAIProject() || !String(p?.prompt || "").trim();
    $("produceButton").disabled = locked || !isAIProject() || (!String(p?.prompt || "").trim() && !(p?.scene_prompts || []).some((prompt) => String(prompt).trim()));
    $("voiceButton").disabled = locked || !p || !String(p.narration_text || "").trim();
    $("voiceEnabled").disabled = locked || !isAIProject();
    $("saveButton").disabled = locked || !state.dirty;
    updateGenerationStatus();
    updateVoiceStatus();
    updateProductionPlan();
  }

  function updateGenerationStatus() {
    const wangp = state.health?.wangp;
    const options = generationOptions();
    $("presetSummary").textContent = "832 × 480 · " + options.frames + " frame · 16 fps · " + options.steps + " langkah · " + formatSeconds(options.frames / 16) + " detik per klip";
    let detail = wangp?.detail || "Memeriksa sambungan WanGP…";
    if (wangp?.web_ui_running) detail = "WanGP masih berjalan di terminal lain. Hentikan terminal WanGP dengan Ctrl+C, lalu klik ↻ pada Kesiapan perangkat. Menutup tab browser saja belum menghentikan proses.";
    else if (wangp?.ready) detail = "WanGP siap. Studio akan menjalankan model lokal dengan pilihan di atas dan menampilkan catatan prosesnya.";
    if (["generation", "production"].includes(state.job?.type) && isRunning()) detail = "WanGP sedang berjalan melalui Studio. Biarkan terminal Studio tetap terbuka sampai selesai.";
    $("generationStatus").textContent = detail;
    $("generationStatus").classList.toggle("needs-attention", Boolean(wangp && !wangp.ready));
  }

  function updateProductionPlan() {
    if (!isAIProject()) return;
    const options = generationOptions();
    const target = Number(state.current.target_duration_seconds ?? 10);
    const scenes = state.current.scene_prompts || [];
    let text;
    if (options.frames === 17) {
      text = "Preset 1,06 detik dipakai untuk klip uji. Pilih klip 3,06 atau 5,06 detik untuk membuat video lengkap.";
    } else if (!Number.isInteger(target) || target < 10 || target > 30) {
      text = "Pilih target video lengkap antara 10 dan 30 detik.";
    } else {
      const count = Math.max(Math.ceil(target * 16 / options.frames), scenes.length);
      text = "Rencana awal: " + count + " klip untuk sekitar " + target + " detik. " + (voiceOptions().enabled ? "Narasi dibuat lebih dulu; jumlah klip menyesuaikan jika narasinya lebih panjang. " : "Narasi belum disertakan. ") + "Seluruh proses dapat memerlukan waktu lebih lama daripada satu klip uji.";
    }
    $("productionPlan").textContent = text;
  }

  function renderVoiceChoices() {
    const selected = voiceOptions().voice_id || "";
    const voices = state.health?.voice?.voices || [];
    $("voiceSelect").replaceChildren(option("", "Otomatis · suara Indonesia yang terpasang"));
    for (const voice of voices) $("voiceSelect").append(option(voice.id, (voice.name || voice.id) + " · " + (voice.language || "id-ID")));
    if (selected && !voices.some((voice) => voice.id === selected)) $("voiceSelect").append(option(selected, "Suara tersimpan · belum ditemukan pada pemeriksaan ini"));
    $("voiceSelect").value = selected;
  }

  function updateVoiceStatus() {
    const voice = state.health?.voice;
    $("voiceStatus").textContent = voice?.detail || "Memeriksa suara Windows bahasa Indonesia…";
    $("voiceStatus").classList.toggle("needs-attention", Boolean(voice && !voice.ready));
    $("voiceSetupHint").hidden = !voice || voice.ready;
  }

  function showVoiceOutput(output) {
    const url = safeLocalURL(output?.audio_url);
    const player = $("voicePlayer");
    $("voiceResult").hidden = !url;
    if (!url) {
      player.pause();
      player.removeAttribute("src");
      player.load();
      return;
    }
    if (player.getAttribute("src") !== url) {
      player.pause();
      player.src = url;
    }
    const download = new URL(url);
    download.searchParams.set("download", "1");
    $("downloadVoice").href = download.href;
    const stale = (typeof output.text === "string" && output.text !== (state.current?.narration_text || "")) || (voiceOptions().voice_id && output.voice_id && voiceOptions().voice_id !== output.voice_id);
    $("voiceResultInfo").textContent = (output.voice_name || "Suara Windows") + " · " + formatSeconds(output.duration_seconds) + " detik" + (stale ? " · naskah atau pilihan suara berubah; buat ulang untuk memperbarui audio" : "");
    $("voiceResultInfo").classList.toggle("needs-attention", stale);
  }

  function updateCreateMode() {
    const ai = $("newMode").value === "ai";
    $("newPresetNote").hidden = !ai;
    $("newFormatFields").hidden = ai;
    $("newAspect").disabled = ai;
    $("newDuration").disabled = ai;
    $("newModeNote").textContent = ai
      ? "Mulai dengan klip 3,06 detik dan 20 langkah, lalu buat video lengkap dengan target awal 10 detik."
      : "Susun gambar, video, teks, dan rekaman audio yang kamu unggah; durasi awal 3–30 detik.";
    $("newPrompt").placeholder = ai
      ? "A yellow mining truck slowly drives along a dry dirt road. Static camera, natural daylight, one continuous shot."
      : "Ceritakan pesan, suasana, dan susunan video yang kamu inginkan.";
  }

  async function openCreate() {
    if (state.busy || isRunning()) return;
    try {
      await busy(async () => { await saveCurrent(); });
      $("createForm").reset();
      updateCreateMode();
      $("createError").hidden = true;
      $("createDialog").showModal();
      $("newTitle").focus();
    } catch (error) { toast(error.message, true); }
  }

  async function createProject(event) {
    event.preventDefault();
    $("createSubmitButton").disabled = true;
    $("createError").hidden = true;
    try {
      const ai = $("newMode").value === "ai";
      const payload = { mode: ai ? "ai" : "assembly", title: $("newTitle").value.trim(), prompt: $("newPrompt").value, aspect: ai ? "16:9" : $("newAspect").value, duration_seconds: ai ? 49 / 16 : Number($("newDuration").value), narration_text: "", voiceover: { enabled: false, voice_id: "" } };
      if (ai) Object.assign(payload, { generation_settings: { frames: 49, steps: 20 }, target_duration_seconds: 10, scene_prompts: [] });
      const result = await api("/api/projects", "POST", payload);
      selectProject(result.project);
      $("createDialog").close();
      toast(ai ? "Proyek AI siap. Coba satu klip terlebih dahulu, atau isi narasi lalu buat video lengkap." : "Proyek dibuat. Masukkan aset visual untuk mulai menyusun video.");
      $(ai ? "projectPrompt" : "projectTitle").focus();
    } catch (error) { showError(error.message, "createError"); }
    finally { $("createSubmitButton").disabled = false; }
  }

  async function createDemo() {
    if (state.busy || isRunning()) return;
    try {
      await busy(async () => {
        await saveCurrent();
        const result = await api("/api/demo", "POST", {});
        selectProject(result.project);
      });
      toast("Proyek contoh siap. Klik Ekspor susunan untuk menguji alurnya.");
    } catch (error) { toast(error.message, true); }
  }

  async function uploadFiles(fileList) {
    if (!state.current || state.busy || isRunning()) return;
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const rejected = files.filter((file) => !allowedExtensions.test(file.name));
    if (rejected.length) { toast("Format belum didukung: " + rejected.map((f) => f.name).join(", "), true); return; }
    try {
      await busy(async () => {
        await saveCurrent();
        $("uploadStatus").hidden = false;
        let index = 0;
        for (const file of files) {
          index += 1;
          $("uploadStatus").textContent = "Memasukkan " + index + "/" + files.length + ": " + file.name;
          const result = await api(projectURL("/assets?name=" + encodeURIComponent(file.name)), "POST", file, true);
          state.current = result.project;
          upsert(result.project);
        }
        renderCurrent();
        renderProjects();
        markSaved();
      });
      toast(files.length + " aset ditambahkan. Periksa pilihan visual pada setiap shot.");
    } catch (error) {
      renderCurrent();
      toast(error.message, true);
    } finally { $("uploadStatus").hidden = true; $("fileInput").value = ""; }
  }

  function showPreviewMetadata(output) {
    if (!state.current) return;
    const hasOutput = Boolean(safeLocalURL(output?.output_url));
    const width = Number(output?.width);
    const height = Number(output?.height);
    $("previewFormat").textContent = hasOutput && width > 0 && height > 0 ? width + " × " + height : state.current.aspect;
    $("previewDuration").textContent = formatSeconds(hasOutput && Number(output.duration_seconds) > 0 ? output.duration_seconds : effectiveDuration()) + " detik";
    $("previewFps").textContent = (hasOutput && Number(output.fps) > 0 ? output.fps : state.current.fps || 24) + " fps";
    $("previewScreen").classList.toggle("portrait", hasOutput && width > 0 && height > 0 ? height > width : state.current.aspect === "9:16");
    $("previewKind").hidden = !hasOutput;
    $("previewKind").textContent = output?.native_generation ? "MP4 asli WanGP · tanpa voiceover" : output?.production ? "Video lengkap · " + (output.has_audio ? "dengan narasi" : "tanpa narasi") : "Hasil ekspor susunan";
  }

  function showOutput(output) {
    const url = safeLocalURL(output?.output_url);
    const video = $("resultVideo");
    showPreviewMetadata(output);
    if (!url) {
      video.pause();
      video.removeAttribute("src");
      video.load();
      video.hidden = true;
      $("previewPlaceholder").hidden = false;
      $("resultActions").hidden = true;
      return;
    }
    video.src = url + (url.includes("?") ? "&" : "?") + "v=" + encodeURIComponent(output.id || output.job_id || output.updated_at || Date.now());
    video.hidden = false;
    $("previewPlaceholder").hidden = true;
    $("resultActions").hidden = false;
    const downloadURL = new URL(url);
    downloadURL.searchParams.set("download", "1");
    $("downloadVideo").href = downloadURL.href;
    $("outputNote").textContent = output.native_generation
      ? "Klip asli sudah siap diunduh. Teks/audio dan perubahan susunan baru diterapkan melalui Ekspor susunan."
      : output.production ? "Putar hasilnya untuk meninjau adegan, narasi, dan subtitle. Susunan hasil produksi dapat diedit di bawah." : "Tinjau video dan audio sebelum digunakan.";
    const subtitleURL = safeLocalURL(output.subtitles_url || output.srt_url);
    $("downloadSubtitles").hidden = !subtitleURL;
    if (subtitleURL) $("downloadSubtitles").href = subtitleURL;
  }

  async function startRender() {
    if (!state.current || state.busy || isRunning()) return;
    $("renderError").hidden = true;
    $("jobWarnings").hidden = true;
    try {
      await busy(async () => {
        await saveCurrent();
        validateDraft();
        const result = await api(projectURL("/render"), "POST", {});
        state.job = result.job;
        localSet("studio-video-job-" + state.current.id, state.job.id);
        renderJob();
      });
      if (isRunning()) pollJob();
    } catch (error) { showError(error.message); syncControls(); }
  }

  async function startGeneration() {
    if (!isAIProject() || state.busy || isRunning()) return;
    $("renderError").hidden = true;
    $("jobWarnings").hidden = true;
    try {
      await busy(async () => {
        await saveCurrent();
        if (!String(state.current.prompt || "").trim()) throw new Error("Isi prompt untuk membuat klip terlebih dahulu.");
        const latest = await refreshHealth(true, true);
        if (!latest.capabilities?.ffprobe) throw new Error("ffprobe diperlukan untuk memeriksa MP4 yang dihasilkan. Lihat Kesiapan perangkat.");
        if (!latest.wangp?.ready) throw new Error(latest.wangp?.web_ui_running
          ? "Hentikan WanGP melalui Ctrl+C di terminal WanGP, lalu coba Generate lagi. Menutup tab browser saja belum menghentikan model."
          : latest.wangp?.detail || "WanGP belum siap. Periksa Kesiapan perangkat dan konfigurasi folder WanGP.");
        const result = await api(projectURL("/generate"), "POST", {});
        state.job = result.job;
        localSet("studio-video-job-" + state.current.id, state.job.id);
        renderJob();
      });
      if (isRunning()) pollJob();
    } catch (error) { showError(error.message); toast(error.message, true); syncControls(); }
  }

  function requireWanGP(health) {
    if (!health.capabilities?.ffprobe) throw new Error("ffprobe diperlukan untuk memeriksa MP4. Lihat Kesiapan perangkat.");
    if (!health.wangp?.ready) throw new Error(health.wangp?.web_ui_running
      ? "Hentikan WanGP melalui Ctrl+C di terminal WanGP, lalu coba lagi. Menutup tab browser saja belum menghentikan model."
      : health.wangp?.detail || "WanGP belum siap. Periksa Kesiapan perangkat.");
  }

  function requireVoice(health) {
    if (!String(state.current?.narration_text || "").trim()) throw new Error("Isi naskah yang akan dibacakan pada bagian Narasi bahasa Indonesia.");
    if (!health.capabilities?.ffprobe) throw new Error("ffprobe diperlukan untuk memeriksa audio narasi. Lihat Kesiapan perangkat.");
    if (!health.voice?.ready) throw new Error(health.voice?.detail || "Suara Windows bahasa Indonesia belum tersedia. Tambahkan suara Bahasa Indonesia di pengaturan Windows, lalu periksa ulang.");
  }

  async function startProduction() {
    if (!isAIProject() || state.busy || isRunning()) return;
    $("renderError").hidden = true;
    $("jobWarnings").hidden = true;
    try {
      await busy(async () => {
        await saveCurrent();
        validateDraft();
        if (!String(state.current.prompt || "").trim() && !(state.current.scene_prompts || []).length) throw new Error("Isi prompt utama atau prompt per adegan terlebih dahulu.");
        if (generationOptions().frames === 17) throw new Error("Pilih panjang klip 3,06 atau 5,06 detik untuk video lengkap. Preset 1,06 detik hanya untuk klip uji.");
        const latest = await refreshHealth(true, true);
        requireWanGP(latest);
        if (!latest.capabilities?.ffmpeg) throw new Error("FFmpeg diperlukan untuk menggabungkan video lengkap.");
        if (voiceOptions().enabled) requireVoice(latest);
        const result = await api(projectURL("/produce"), "POST", {});
        state.job = result.job;
        localSet("studio-video-job-" + state.current.id, state.job.id);
        renderJob();
      });
      if (isRunning()) pollJob();
    } catch (error) { showError(error.message); toast(error.message, true); syncControls(); }
  }

  async function startVoiceover() {
    if (!state.current || state.busy || isRunning()) return;
    $("renderError").hidden = true;
    $("jobWarnings").hidden = true;
    try {
      await busy(async () => {
        await saveCurrent();
        const latest = await refreshHealth(true, true);
        requireVoice(latest);
        const result = await api(projectURL("/voiceover"), "POST", {});
        state.job = result.job;
        localSet("studio-video-job-" + state.current.id, state.job.id);
        renderJob();
      });
      if (isRunning()) pollJob();
    } catch (error) { showError(error.message); toast(error.message, true); syncControls(); }
  }

  function renderJob() {
    const job = state.job;
    if (!job) return;
    if (terminalStates.has(job.state) && job.result?.project && !state.appliedJobs.has(job.id)) {
      if (job.result.project.id === state.current?.id && !state.dirty) {
        state.current = job.result.project;
        upsert(state.current);
        renderCurrent();
        renderProjects();
        markSaved();
      }
      state.appliedJobs.add(job.id);
    }
    $("jobPanel").hidden = false;
    const indeterminate = job.progress == null && isRunning();
    const percentage = Number.isFinite(Number(job.progress)) ? Math.max(0, Math.min(100, Number(job.progress))) : 0;
    if (indeterminate) $("jobProgress").removeAttribute("value");
    else $("jobProgress").value = job.state === "done" ? 100 : percentage;
    $("jobPercent").textContent = indeterminate ? "Sedang berjalan" : job.state === "done" ? "Selesai" : job.progress == null ? "" : Math.round(percentage) + "%";
    $("jobStage").textContent = job.stage || (job.state === "queued" ? "Dalam antrean" : "Memproses");
    $("jobMessage").textContent = job.message || "";
    $("cancelButton").hidden = !isRunning();
    const lines = Array.isArray(job.log) ? job.log : [];
    $("jobLogDetails").hidden = !lines.length;
    $("jobLog").textContent = lines.map((line) => typeof line === "string" ? line : line.message || JSON.stringify(line)).join("\n");
    const logURL = safeLocalURL(job.log_url || job.result?.log_url);
    $("downloadJobLog").hidden = !logURL;
    if (logURL) $("downloadJobLog").href = logURL;
    const warnings = job.warnings || job.result?.warnings;
    $("jobWarnings").hidden = !warnings?.length;
    if (warnings?.length) $("jobWarnings").textContent = (Array.isArray(warnings) ? warnings : [warnings]).map((w) => typeof w === "string" ? w : w.message || String(w)).join("\n");
    if (job.state === "done") {
      localSet("studio-video-job-" + state.current.id, "");
      if (job.type === "voiceover") {
        $("jobStage").textContent = "Narasi siap";
        showVoiceOutput(state.current.last_voiceover || job.result);
      } else {
        $("jobStage").textContent = "Video siap";
        const output = { ...job.result, ...job, output_url: job.output_url || job.result?.output_url };
        if (safeLocalURL(output.output_url)) {
          state.outputs.set(state.current.id, output);
          showOutput(output);
        }
      }
    } else if (job.state === "error") {
      localSet("studio-video-job-" + state.current.id, "");
      $("jobStage").textContent = job.type === "generation" ? "Klip belum berhasil" : job.type === "voiceover" ? "Narasi belum berhasil" : job.type === "production" ? "Video lengkap belum selesai" : "Ekspor belum berhasil";
      showError(typeof job.error === "string" ? job.error : job.error?.message || job.message || "Proses berhenti. Periksa laporan dan coba lagi.");
    } else if (job.state === "cancelled") {
      localSet("studio-video-job-" + state.current.id, "");
      $("jobStage").textContent = "Proses dihentikan";
    }
    syncControls();
  }

  async function pollJob() {
    if (!state.job || !isRunning()) return;
    const id = state.job.id;
    try {
      const result = await api("/api/jobs/" + encodeURIComponent(id));
      if (state.job?.id !== id) return;
      state.job = result.job;
      renderJob();
      if (isRunning()) state.pollTimer = setTimeout(pollJob, 1000);
      else if (state.job.state === "done") toast(state.job.type === "generation" ? "Klip WanGP selesai dan masuk ke aset. MP4 asli siap diunduh." : state.job.type === "voiceover" ? "Narasi selesai dan dipilih sebagai track audio. Dengarkan hasilnya pada panel narasi." : state.job.type === "production" ? "Video lengkap selesai. Putar hasilnya untuk memeriksa visual, narasi, dan subtitle." : "Ekspor susunan selesai. Video siap ditinjau dan diunduh.");
    } catch (error) {
      if (state.job?.id !== id) return;
      showError(error.message + " Status proses belum dapat diperbarui.");
      if (error.status === 404) {
        state.job.state = "error";
        state.job.error = "Status proses tidak ditemukan. Aplikasi mungkin dimulai ulang; periksa proyek sebelum menjalankan lagi.";
        renderJob();
      } else state.pollTimer = setTimeout(pollJob, 2500);
    }
  }

  async function cancelRender() {
    if (!isRunning()) return;
    $("cancelButton").disabled = true;
    try {
      const result = await api("/api/jobs/" + encodeURIComponent(state.job.id) + "/cancel", "POST", {});
      if (result.job) state.job = result.job;
      else state.job.cancel_requested = true;
      $("jobMessage").textContent = "Menghentikan proses…";
      renderJob();
    } catch (error) { toast(error.message, true); syncControls(); }
  }

  async function refreshHealth(force = false, strict = false) {
    $("refreshHealthButton").disabled = true;
    try {
      const health = await api(force === true ? "/api/health?refresh=1" : "/api/health");
      state.health = health;
      $("healthChecks").replaceChildren();
      const checks = [...(health.checks || [])];
      if (health.wangp && !checks.some((check) => /wangp/i.test(check.name))) checks.push({ name: "WanGP", ok: health.wangp.ready, detail: health.wangp.web_ui_running ? "Masih aktif di terminal lain. Hentikan dengan Ctrl+C sebelum generate dari Studio." : health.wangp.detail });
      if (!checks.some((check) => /voiceover|tts|suara windows/i.test(check.name))) checks.push({ name: "Suara Windows Indonesia", ok: Boolean(health.voice?.ready), detail: health.voice?.detail || "Suara Windows belum dapat diperiksa." });
      for (const check of checks) {
        const row = element("li");
        const indicator = element("span", "health-indicator" + (check.ok ? "" : " warning"), check.ok ? "✓" : "!");
        indicator.setAttribute("aria-label", check.ok ? "Siap" : "Perlu perhatian");
        const content = element("div");
        content.append(element("strong", "", check.name), element("small", "", check.detail || ""));
        row.append(indicator, content);
        $("healthChecks").append(row);
      }
      if (!checks.length) $("healthChecks").append(element("li", "muted small", "Belum ada hasil pemeriksaan."));
      renderVoiceChoices();
      syncControls();
      return health;
    } catch (error) {
      $("healthChecks").replaceChildren(element("li", "muted small", error.message));
      if (strict) throw error;
    } finally { $("refreshHealthButton").disabled = false; }
  }

  function connectEvents() {
    for (const id of ["newProjectButton", "emptyNewButton"]) $(id).addEventListener("click", openCreate);
    for (const id of ["demoButton", "emptyDemoButton"]) $(id).addEventListener("click", createDemo);
    $("createForm").addEventListener("submit", createProject);
    $("newMode").addEventListener("change", updateCreateMode);
    for (const id of ["closeDialogButton", "cancelDialogButton"]) $(id).addEventListener("click", () => $("createDialog").close());
    $("projectTitle").addEventListener("input", (event) => { state.current.title = event.target.value; markDirty(); });
    $("projectPrompt").addEventListener("input", (event) => { state.current.prompt = event.target.value; markDirty(); });
    $("generationFrames").addEventListener("change", (event) => { state.current.generation_settings = { ...generationOptions(), frames: Number(event.target.value) }; markDirty(); });
    $("generationSteps").addEventListener("change", (event) => { state.current.generation_settings = { ...generationOptions(), steps: Number(event.target.value) }; markDirty(); });
    $("targetDuration").addEventListener("input", (event) => { state.current.target_duration_seconds = Number(event.target.value); markDirty(); });
    $("scenePrompts").addEventListener("input", (event) => { state.current.scene_prompts = scenePromptsFromText(event.target.value); markDirty(); });
    $("voiceEnabled").addEventListener("change", (event) => { state.current.voiceover = { ...voiceOptions(), enabled: event.target.checked }; markDirty(); });
    $("narrationText").addEventListener("input", (event) => { state.current.narration_text = event.target.value; showVoiceOutput(state.current.last_voiceover); markDirty(); });
    $("voiceSelect").addEventListener("change", (event) => { state.current.voiceover = { ...voiceOptions(), voice_id: event.target.value }; showVoiceOutput(state.current.last_voiceover); markDirty(); });
    $("projectAspect").addEventListener("change", (event) => { state.current.aspect = event.target.value; updateDuration(); markDirty(); });
    $("projectDuration").addEventListener("change", () => distributeDuration(false));
    $("distributeButton").addEventListener("click", () => distributeDuration(true));
    $("audioSelect").addEventListener("change", (event) => { state.current.audio_asset_id = event.target.value || null; markDirty(); });
    $("saveButton").addEventListener("click", async () => { try { await busy(saveCurrent); toast("Perubahan tersimpan."); } catch (error) { toast(error.message, true); } });
    $("dropZone").addEventListener("click", () => $("fileInput").click());
    $("fileInput").addEventListener("change", (event) => uploadFiles(event.target.files));
    for (const name of ["dragenter", "dragover"]) $("dropZone").addEventListener(name, (event) => { event.preventDefault(); if (!state.busy && !isRunning()) $("dropZone").classList.add("dragging"); });
    for (const name of ["dragleave", "dragend"]) $("dropZone").addEventListener(name, () => $("dropZone").classList.remove("dragging"));
    $("dropZone").addEventListener("drop", (event) => { event.preventDefault(); $("dropZone").classList.remove("dragging"); uploadFiles(event.dataTransfer.files); });
    document.addEventListener("dragover", (event) => { if (Array.from(event.dataTransfer?.types || []).includes("Files")) event.preventDefault(); });
    document.addEventListener("drop", (event) => { if (Array.from(event.dataTransfer?.types || []).includes("Files")) event.preventDefault(); });
    $("renderButton").addEventListener("click", startRender);
    $("generateButton").addEventListener("click", startGeneration);
    $("produceButton").addEventListener("click", startProduction);
    $("voiceButton").addEventListener("click", startVoiceover);
    $("cancelButton").addEventListener("click", cancelRender);
    $("refreshHealthButton").addEventListener("click", () => refreshHealth(true));
    window.addEventListener("beforeunload", (event) => { if (state.dirty) { event.preventDefault(); event.returnValue = ""; } });
  }

  async function init() {
    connectEvents();
    try {
      await busy(async () => {
        const session = await api("/api/session");
        state.token = session.token;
        if (!state.token) throw new Error("Sesi studio belum siap. Muat ulang halaman dari aplikasi lokal.");
        const [projectResult] = await Promise.all([api("/api/projects"), refreshHealth()]);
        state.projects = projectResult.projects || [];
        renderProjects();
        const remembered = localGet("studio-video-last-project");
        const project = state.projects.find((p) => p.id === remembered) || state.projects[0];
        if (project) {
          const result = await api("/api/projects/" + encodeURIComponent(project.id));
          selectProject(result.project);
        }
      });
    } catch (error) {
      setConnection(false);
      showError(error.message + " Buka studio melalui peluncur aplikasi, bukan dengan membuka file HTML langsung.", "fatalError");
      $("projectList").replaceChildren(element("p", "muted small sidebar-empty", "Proyek belum dapat dimuat."));
    }
  }

  init();
})();
