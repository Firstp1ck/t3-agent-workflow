(() => {
  const theme=JSON.parse(document.getElementById('agent-monitor-theme').textContent);
  const variables={canvas:'--background',foreground:'--foreground',accent:'--chart-1',surface:'--card',surfaceOverlay:'--popover',border:'--border',secondary:'--secondary',focus:'--ring',mutedForeground:'--muted-foreground'};
  document.documentElement.dataset.appearance=theme.appearance==='light'?'light':'dark';
  for (const [key,value] of Object.entries(theme.colors || {})) {
    if (variables[key] && /^#[0-9a-f]{6}$/i.test(value)) document.documentElement.style.setProperty(variables[key],value);
  }
})();
