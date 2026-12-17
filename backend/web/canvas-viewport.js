(() => {
  'use strict';
  const studio = document.querySelector('#studio');
  const editor = document.querySelector('#editor');
  const tools = editor.querySelector('.canvas-bottom');
  const menu = document.querySelector('#project-menu');
  const viewport = window.visualViewport;

  function workAreaOverlap() {
    // Only compensate for a window crossing the work area, not for the
    // entire taskbar on every screen. Maximized windows can include a thin
    // invisible resize border. Fullscreen windows own the entire screen.
    if (window !== window.top || document.fullscreenElement || screen.availHeight >= screen.height ||
        matchMedia('(display-mode: fullscreen)').matches || !window.outerWidth) return 0;
    const bottom = (screen.availTop ?? 0) + screen.availHeight;
    const overlap = window.screenY + window.outerHeight - bottom;
    if (!(overlap > 10 && overlap <= 160)) return 0;
    // Screen coordinates use desktop pixels. Approximate the page zoom
    // without interpreting display scaling as browser zoom.
    return Math.ceil(overlap * window.innerWidth / window.outerWidth);
  }

  function measure() {
    // A pinch zoom should pan the page, not continually resize the canvas.
    const covered = viewport && viewport.scale === 1
      ? window.innerHeight - viewport.offsetTop - viewport.height : 0;
    const inset = Math.max(0, Math.ceil(covered), workAreaOverlap());
    studio.style.setProperty('--canvas-covered', inset + 'px');
    studio.style.setProperty('--canvas-footer-height',
      (editor.hasAttribute('data-tools-top') ? 0 : tools.offsetHeight) + 'px');
  }

  const zoom = document.createElement('div');
  zoom.className = 'canvas-zoom-buttons';
  zoom.setAttribute('role', 'group');
  zoom.setAttribute('aria-label', '画布缩放');
  tools.append(zoom);
  zoom.append(...tools.querySelectorAll('#zoom-out, #zoom-reset, #zoom-in, #fit-cards'));

  // The browser may not expose a taskbar or an external overlay. Keep a
  // reachable control above the canvas, reusing the very same toolbar.
  const preference = 'director-canvas-tools-position';
  const toggle = document.createElement('button');
  toggle.id = 'move-canvas-tools';
  toggle.type = 'button';
  toggle.setAttribute('role', 'menuitem');
  if ('popover' in menu) toggle.tabIndex = -1;
  menu.append(toggle);
  function dock(top) {
    editor.toggleAttribute('data-tools-top', top);
    toggle.textContent = top ? '工具栏移回底部' : '底栏移至顶部';
    measure();
  }
  toggle.addEventListener('click', () => {
    const top = !editor.hasAttribute('data-tools-top');
    dock(top);
    try { localStorage.setItem(preference, top ? 'top' : 'bottom'); } catch {}
  });
  let top = false;
  try { top = localStorage.getItem(preference) === 'top'; } catch {}
  dock(top);

  // Window bounds and the visual viewport can settle several frames apart
  // when the browser maximizes or moves between displays with different DPI.
  let settled;
  function refresh() {
    measure();
    clearTimeout(settled);
    settled = setTimeout(measure, 150);
  }
  for (const event of ['director-project-opened', 'resize', 'focus', 'pageshow']) {
    window.addEventListener(event, refresh);
  }
  document.addEventListener('fullscreenchange', refresh);
  // Moving a window between displays need not fire resize.
  document.documentElement.addEventListener('pointerenter', refresh);
  viewport?.addEventListener('resize', refresh);
  viewport?.addEventListener('scroll', measure);
  if (window.ResizeObserver) new ResizeObserver(measure).observe(tools);
})();
