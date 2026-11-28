// Keep the native disclosures as triggers while their content floats above the graph.
document.querySelectorAll('.bubble-disclosure').forEach(details => {
  const trigger = details.querySelector('summary');
  const panel = details.querySelector('.info-bubble');
  const mobile = matchMedia('(max-width:760px)');
  const sheet = window.workflowMobileSheet;
  const isPopover = () => panel.matches(':popover-open');
  const isOpen = () => isPopover() || sheet.isOpen(panel);
  function position() {
    if (!isPopover()) return;
    const anchor = trigger.getBoundingClientRect();
    const top = document.body.dataset.mode === 'live' ? 64 : 12;
    if (anchor.bottom < top || anchor.top > innerHeight) {
      panel.hidePopover();
      return;
    }
    const gap = 12, gutter = 16;
    const below = innerHeight - anchor.bottom - gap - gutter;
    const above = anchor.top - gap - top;
    const placement = below >= Math.min(panel.scrollHeight, 320) || below >= above ? 'below' : 'above';
    panel.style.maxHeight = Math.max(0, placement === 'below' ? below : above) + 'px';
    const left = Math.max(gutter, Math.min(anchor.left, innerWidth - panel.offsetWidth - gutter));
    panel.style.left = left + 'px';
    panel.style.top = (placement === 'below' ? anchor.bottom + gap : anchor.top - gap - panel.offsetHeight) + 'px';
    panel.style.setProperty('--tail-x', Math.max(24, Math.min(anchor.left + anchor.width / 2 - left, panel.offsetWidth - 24)) + 'px');
    panel.dataset.placement = placement;
  }
  function show() {
    if (mobile.matches) {
      if (isPopover()) panel.hidePopover();
      sheet.open(panel, trigger, () => { details.open = false; });
    } else {
      if (!isPopover()) panel.showPopover();
      position();
    }
  }
  details.addEventListener('toggle', () => {
    if (details.open) {
      show();
    } else {
      sheet.close(panel);
      if (isPopover()) panel.hidePopover();
    }
  });
  panel.addEventListener('toggle', () => {
    if (!isOpen()) details.open = false;
  });
  function close() {
    sheet.close(panel);
    if (isPopover()) panel.hidePopover();
    details.open = false;
    trigger.focus({preventScroll:true});
  }
  panel.querySelector('.bubble-close').addEventListener('click', close);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && isPopover() && !document.getElementById('manual-copy').open) {
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
    }
  }, true);
  mobile.addEventListener('change', () => { if (details.open) show(); });
  window.addEventListener('resize', position);
  window.addEventListener('scroll', position, {capture:true, passive:true});
  const observer = new ResizeObserver(position);
  observer.observe(panel);
  observer.observe(details.parentElement);
});
