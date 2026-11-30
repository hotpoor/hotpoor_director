(() => {
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  }[char]));

  function localPoster(url) {
    if (typeof url !== 'string' || !url.startsWith('/') || url.startsWith('//')) return '';
    const match = url.match(/^(?:\/hotpoor\/director)?\/api\/(?:assets\/[0-9a-f]{32}|outputs\/[0-9a-f]{32}\/\d+|storage\/uploads\/[0-9a-f]{32}\/read)$/);
    return match ? url.replace(/\/read$/, '')+'/poster' : '';
  }

  function markup(url, {poster = localPoster(url), label = '视频', thumbnail = false, range} = {}) {
    const image = poster ? ` poster="${escape(poster)}"` : '';
    const source = thumbnail ? '' : ` data-video-source="${escape(url)}"`;
    const clip = range ? ` data-review-start="${escape(range.start)}" data-review-end="${escape(range.end)}"` : '';
    const video = `<video${source}${image}${clip} preload="none" playsinline aria-label="${escape(label)}"></video>`;
    if (thumbnail) return video;
    return `<div class="deferred-video">${video}<button type="button" class="quiet deferred-video-play" aria-label="播放 ${escape(label)}">▶</button></div>`;
  }

  function activate(video) {
    if (!video?.dataset.videoSource) return;
    video.src = video.dataset.videoSource;
    delete video.dataset.videoSource;
    video.controls = true;
    video.nextElementSibling.hidden = true;
  }

  document.addEventListener('click', event => {
    const button = event.target.closest?.('.deferred-video-play');
    if (!button) return;
    const video = button.previousElementSibling;
    activate(video);
    video.focus();
    video.play().catch(() => {});
  });

  window.directorVideo = {markup, activate, posterForUrl: localPoster};
})();
