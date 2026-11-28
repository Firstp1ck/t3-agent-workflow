(() => {
  'use strict';
  const root = document.getElementById('agent-workflow');
  const workflow = window.agentWorkflow;
  const $ = id => document.getElementById(id);
  const mobileMedia = matchMedia('(max-width:760px)');
  const detailSheet = $('mobile-detail-sheet');
  let mobileSheet = null;
  let sheetDrag = null;

  function finishMobileSheet(panel) {
    if (mobileSheet?.panel !== panel) return;
    const previous = mobileSheet;
    mobileSheet = null;
    sheetDrag = null;
    detailSheet.close();
    previous.placeholder.replaceWith(panel);
    for (const [name, value] of previous.attributes) {
      if (value === null) panel.removeAttribute(name);
      else panel.setAttribute(name, value);
    }
    document.documentElement.classList.remove('mobile-sheet-open');
    detailSheet.style.removeProperty('--sheet-drag');
    delete detailSheet.dataset.dragging;
  }

  function dismissMobileSheet(restoreFocus = true) {
    if (!mobileSheet) return;
    const {panel, opener, onDismiss} = mobileSheet;
    finishMobileSheet(panel);
    onDismiss();
    if (restoreFocus && opener?.isConnected) opener.focus({preventScroll:true});
  }

  function openMobileSheet(panel, opener, onDismiss = () => workflow.close()) {
    if (!mobileMedia.matches) return;
    if (mobileSheet?.panel === panel) return;
    dismissMobileSheet(false);
    const placeholder = document.createComment('mobile detail panel');
    const attributes = ['role', 'aria-modal', 'popover'].map(name => [name, panel.getAttribute(name)]);
    panel.before(placeholder);
    mobileSheet = {panel, opener, placeholder, attributes, onDismiss};
    panel.removeAttribute('role');
    panel.removeAttribute('aria-modal');
    panel.removeAttribute('popover');
    detailSheet.removeAttribute('aria-label');
    detailSheet.removeAttribute('aria-labelledby');
    if (panel.hasAttribute('aria-labelledby')) detailSheet.setAttribute('aria-labelledby', panel.getAttribute('aria-labelledby'));
    else detailSheet.setAttribute('aria-label', panel.getAttribute('aria-label') || 'Agent details');
    detailSheet.append(panel);
    document.documentElement.classList.add('mobile-sheet-open');
    detailSheet.showModal();
    panel.querySelector('.detail-heading button, .bubble-close').focus({preventScroll:true});
  }

  window.workflowMobileSheet = Object.freeze({
    open: openMobileSheet,
    close(panel, restoreFocus = false) {
      if (mobileSheet?.panel === panel) dismissMobileSheet(restoreFocus);
    },
    isOpen: panel => mobileSheet?.panel === panel,
  });

  root.addEventListener('workflow:closed', () => finishMobileSheet($('workflow-detail')));
  detailSheet.addEventListener('cancel', event => {
    event.preventDefault();
    dismissMobileSheet();
  });
  detailSheet.addEventListener('pointerdown', event => {
    if (!mobileSheet || !event.isPrimary || event.button !== 0 || $('manual-copy').open) return;
    if (!event.target.closest('.sheet-handle, .detail-heading, .info-bubble-heading, .eyebrow') || event.target.closest('button, a, input, textarea, select')) return;
    sheetDrag = {id:event.pointerId, x:event.clientX, y:event.clientY, distance:0};
    detailSheet.setPointerCapture(event.pointerId);
    detailSheet.dataset.dragging = '';
  });
  detailSheet.addEventListener('pointermove', event => {
    if (sheetDrag?.id !== event.pointerId) return;
    const downward = event.clientY - sheetDrag.y;
    sheetDrag.distance = downward > Math.abs(event.clientX - sheetDrag.x) ? Math.max(0, downward) : 0;
    detailSheet.style.setProperty('--sheet-drag', `${sheetDrag.distance}px`);
  });
  function endSheetDrag(event) {
    if (sheetDrag?.id !== event.pointerId) return;
    const dismiss = event.type === 'pointerup' && sheetDrag.distance >= 80;
    sheetDrag = null;
    if (detailSheet.hasPointerCapture(event.pointerId)) detailSheet.releasePointerCapture(event.pointerId);
    delete detailSheet.dataset.dragging;
    detailSheet.style.removeProperty('--sheet-drag');
    if (dismiss) dismissMobileSheet();
  }
  detailSheet.addEventListener('pointerup', endSheetDrag);
  detailSheet.addEventListener('pointercancel', endSheetDrag);
  detailSheet.addEventListener('click', event => {
    if (event.target !== detailSheet) return;
    const rect = detailSheet.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dismissMobileSheet();
  });

  root.addEventListener('workflow:detail', () => {
    openMobileSheet($('workflow-detail'), root.querySelector('.graph-node[aria-expanded="true"]'));
  });
  mobileMedia.addEventListener('change', () => {
    if (!mobileMedia.matches) dismissMobileSheet();
    else if (!$('workflow-detail').hidden) openMobileSheet($('workflow-detail'), root.querySelector('.graph-node[aria-expanded="true"]'));
  });

})();
