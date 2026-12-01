// uetl — the offline Opus-MT model of the Translator tab.
// A classic script: it shares the global scope with the others, in the order of index.html.

// --------------------------------------------------------- offline Opus-MT
function renderOpusModelStatus(r) {
  const active = ['downloading', 'cancelling', 'busy'].includes(r.status);
  const busy = r.status === 'busy';
  const installed = !!r.installed;
  const status = $('opus-model-status');
  status.className = 'badge' + (
    installed ? ' ok' : busy ? ' warn' : r.status === 'failed' ? ' bad' : ''
  );
  status.textContent = t(installed
    ? 'installed'
    : busy
      ? 'another pair downloading'
      : r.status === 'downloading'
      ? 'downloading'
      : r.status === 'cancelling'
        ? 'cancelling'
        : r.status === 'failed'
          ? 'download failed'
          : r.status === 'cancelled'
            ? 'cancelled'
            : 'not installed');

  const downloaded = Number(r.downloaded_bytes || 0);
  const total = Number(r.total_bytes || r.size_bytes || 0);
  const percent = Math.max(0, Math.min(100, Number(r.progress || 0)));
  $('opus-download-progress').style.width = percent + '%';
  $('opus-download-progress').className = 'bar-fill' + (r.status === 'failed' ? ' bad' : '');
  $('opus-model-name').textContent =
    `${nativeLabel(r.source_lang)} → ${nativeLabel(r.target_lang)}`;
  $('opus-model-card-link').href = r.model_card_url || 'https://huggingface.co';
  $('opus-model-card-link').textContent = `Opus-MT (${r.license || t('model license')})`;
  if (installed) {
    $('opus-download-info').textContent = t('Model files downloaded and verified.');
  } else if (busy) {
    $('opus-download-info').textContent = errText(r) || t('Another language-pair model is downloading.');
  } else if (active) {
    const file = r.file ? ` · ${r.file}` : '';
    const index = r.file_count ? ` · ${tpl('file {n} of {total}', { n: r.file_index, total: r.file_count })}` : '';
    $('opus-download-info').textContent =
      `${percent}% · ${(downloaded / 1048576).toFixed(1)} / ${(total / 1048576).toFixed(1)} MB${file}${index}`;
  } else if (r.status === 'failed') {
    $('opus-download-info').textContent = t('Download failed:') + ' ' + (errText(r) || t('unknown error'));
  } else if (r.status === 'cancelled') {
    $('opus-download-info').textContent = t('Download cancelled. Completed files can be reused if you retry.');
  } else {
    $('opus-download-info').textContent = t('The model has not been downloaded yet.');
  }
  $('opus-model-path').textContent = r.model_dir ? tpl('Folder: {path}', { path: r.model_dir }) : '';

  const downloadButton = $('btn-opus-download');
  downloadButton.disabled = active || installed;
  const sizeMb = Math.ceil(Number(r.size_bytes || 0) / 1048576);
  downloadButton.textContent = installed
    ? t('Model installed')
    : busy
      ? t('Another download is running…')
      : active
      ? t('Downloading…')
      : (sizeMb ? tpl('Download model (~{size} MB)', { size: sizeMb }) : t('Download model'));
  $('btn-opus-cancel').style.display = active ? '' : 'none';
  $('btn-opus-cancel').title = t(busy
    ? 'Cancel the download for the other language pair'
    : 'Cancel this model download');

  clearTimeout(STATE.opusDownloadTimer);
  STATE.opusDownloadTimer = active
    ? setTimeout(refreshOpusModelStatus, 1000)
    : null;
}

async function refreshOpusModelStatus() {
  const r = await askForGame((slug) => API.call('opus_model_status', slug));
  if (!r) return r;  // W25: the player switched games meanwhile
  // W16: a failed read does not leave the status of the game before for the next redraw
  STATE.opusStatus = r.ok ? r : null;
  if (!r || !r.ok) {
    $('opus-model-status').className = 'badge bad';
    $('opus-model-status').textContent = t('unsupported pair');
    $('opus-model-name').textContent = t('No offline model available');
    $('opus-download-progress').style.width = '0%';
    $('opus-download-info').textContent = r?.error || t('Could not read the offline model status.');
    $('opus-model-path').textContent = '';
    $('btn-opus-download').disabled = true;
    $('btn-opus-download').textContent = t('Unavailable for this pair');
    $('btn-opus-cancel').style.display = 'none';
    clearTimeout(STATE.opusDownloadTimer);
    STATE.opusDownloadTimer = null;
    return r;
  }
  renderOpusModelStatus(r);
  return r;
}

async function downloadOpusModel() {
  const r = await API.call('opus_download_model', currentGame());
  if (!r.ok) return toast(errText(r) || t('could not start the model download'), true);
  toast(t(r.already ? 'The offline model is already installed.' : 'Downloading the offline model…'));
  await refreshOpusModelStatus();
}

async function cancelOpusDownload() {
  const r = await API.call('opus_cancel_download');
  if (!r.ok) return toast(errText(r) || t('could not cancel the download'), true);
  toast(t('cancelling the Opus-MT download'));
  await refreshOpusModelStatus();
}
