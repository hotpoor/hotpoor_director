(() => {
  'use strict';

  const selector = '[data-audio-preview]';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  }[char]));

  function markup(url, key, label = '音频') {
    return `<audio data-audio-preview="${esc(key)}" data-audio-url="${esc(url)}" src="${esc(url)}" controls preload="none" aria-label="${esc(label)}"></audio>`;
  }

  function insert(parent, node, before = null) {
    if (node.isConnected && parent.isConnected && parent.moveBefore) parent.moveBefore(node, before);
    else parent.insertBefore(node, before);
  }

  function setHTML(container, html) {
    const players = new Map();
    for (const node of container.querySelectorAll(selector)) {
      if (node.localName !== 'audio' && !node.querySelector(`audio${selector}`)) continue;
      const key = node.dataset.audioPreview;
      if (!players.has(key)) players.set(key, []);
      players.get(key).push(node);
    }
    if (!players.size) {
      container.innerHTML = html;
      return;
    }
    const template = document.createElement('template');
    template.innerHTML = html;
    const previous = [...container.childNodes];
    const reused = new Set();
    const placeholders = [...template.content.querySelectorAll(selector)];
    // Attach the new layout first so moving a player does not disconnect it.
    container.append(template.content);
    for (const placeholder of placeholders) {
      if (!container.contains(placeholder)) continue;
      const node = players.get(placeholder.dataset.audioPreview)?.find(node =>
        !reused.has(node) && node.localName === placeholder.localName &&
        node.dataset.audioUrl === placeholder.dataset.audioUrl);
      if (!node) continue;
      if (node.localName === 'audio') node.setAttribute('aria-label', placeholder.getAttribute('aria-label'));
      insert(placeholder.parentNode, node, placeholder);
      placeholder.remove();
      reused.add(node);
    }
    for (const node of previous) if (!reused.has(node)) node.remove();
  }

  function pause(container) {
    for (const player of container.querySelectorAll(`audio${selector}`)) {
      if (!player.paused) player.pause();
    }
  }

  window.directorAudio = {markup, setHTML, insert, pause};
})();
