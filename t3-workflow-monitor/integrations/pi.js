// Managed by t3-agent-workflow. Project-local lifecycle observations only.
import { spawnSync } from 'node:child_process';
const command = __COMMAND__;
const project = __PROJECT__;
const workflow = __WORKFLOW__;

export default function (pi) {
  let failed = false;
  function emit(event, ctx, extra = {}) {
    const result = spawnSync(command[0], [...command.slice(1), '_hook', '--provider', 'pi', '--event', event, '--project', project, ...(workflow ? ['--workflow', workflow] : [])], {
      input: JSON.stringify({ session_id: ctx.sessionManager.getSessionId(), ...extra }),
      encoding: 'utf8', timeout: 4000, maxBuffer: 1024 * 1024,
    });
    if (result.status !== 0) {
      ctx.ui.notify('Workflow monitoring could not record this event. Rerun t3-agent-workflow setup; your agent can continue.', 'warning');
      return null;
    }
    try { return JSON.parse(result.stdout); }
    catch { ctx.ui.notify('Workflow monitoring returned an invalid response.', 'warning'); return null; }
  }
  pi.on('before_agent_start', async (_event, ctx) => {
    failed = false;
    const result = emit('start', ctx);
    if (result?.context) return { message: { customType: 't3-workflow-context', content: result.context, display: false } };
  });
  pi.on('turn_end', async (event) => {
    failed = event.message?.stopReason === 'error';
  });
  pi.on('agent_settled', async (event, ctx) => emit(failed ? 'error' : event.aborted ? 'close' : 'stop', ctx));
  pi.on('session_shutdown', async (_event, ctx) => emit('close', ctx));
}
