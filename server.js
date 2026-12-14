import crypto from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import express from 'express';

const execFileAsync = promisify(execFile);

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const DATA_DIR = path.join(__dirname, 'data');
const ADMIN_AUTH_FILE = path.join(DATA_DIR, '.admin_auth.json');

const app = express();
const PORT = Number(process.env.PORT) || 3000;
const HOST = '0.0.0.0';

// Ephemeral in-memory fallback signing key when SESSION_SECRET is not provided
const TOKEN_SECRET = process.env.SESSION_SECRET || crypto.randomBytes(32).toString('hex');
const TOKEN_TTL_MS = 12 * 60 * 60 * 1000;

app.use(express.json({ limit: '1mb' }));

function safeJsonParse(raw, fallback) {
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

async function readDataFile(filename, fallback) {
  const resolved = path.resolve(DATA_DIR, filename);
  if (!resolved.startsWith(DATA_DIR + path.sep)) {
    throw new Error('Invalid data file path');
  }
  try {
    const raw = await fs.readFile(resolved, 'utf8');
    return safeJsonParse(raw, fallback);
  } catch {
    return fallback;
  }
}

async function writeDataFileAtomic(filename, payload) {
  const resolved = path.resolve(DATA_DIR, filename);
  if (!resolved.startsWith(DATA_DIR + path.sep)) {
    throw new Error('Invalid data file path');
  }
  await fs.mkdir(DATA_DIR, { recursive: true });
  const tmpPath = `${resolved}.${crypto.randomBytes(6).toString('hex')}.tmp`;
  await fs.writeFile(tmpPath, JSON.stringify(payload, null, 2) + '\n', 'utf8');
  await fs.rename(tmpPath, resolved);
}

function hashPasscode(passcode, saltHex = crypto.randomBytes(16).toString('hex')) {
  const derived = crypto.scryptSync(passcode, saltHex, 64).toString('hex');
  return { salt: saltHex, hash: derived };
}

function verifyScrypt(passcode, salt, expectedHash) {
  const candidate = crypto.scryptSync(passcode, salt, 64);
  const expected = Buffer.from(expectedHash, 'hex');
  if (candidate.length !== expected.length) return false;
  return crypto.timingSafeEqual(candidate, expected);
}

function signToken(role = 'admin') {
  const payload = Buffer.from(
    JSON.stringify({ role, exp: Date.now() + TOKEN_TTL_MS, nonce: crypto.randomBytes(8).toString('hex') })
  ).toString('base64url');
  const sig = crypto.createHmac('sha256', TOKEN_SECRET).update(payload).digest('base64url');
  return `${payload}.${sig}`;
}

function verifyToken(authHeader) {
  if (!authHeader || !authHeader.startsWith('Bearer ')) return null;
  const token = authHeader.slice(7).trim();
  const parts = token.split('.');
  if (parts.length !== 2) return null;
  const [payload, sig] = parts;
  const expectedSig = crypto.createHmac('sha256', TOKEN_SECRET).update(payload).digest('base64url');
  const sigBuf = Buffer.from(sig);
  const expBuf = Buffer.from(expectedSig);
  if (sigBuf.length !== expBuf.length || !crypto.timingSafeEqual(sigBuf, expBuf)) {
    return null;
  }
  try {
    const data = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8'));
    if (!data.exp || Date.now() > Number(data.exp)) return null;
    return data;
  } catch {
    return null;
  }
}

async function getAuthConfigState() {
  const envPasscode = (process.env.DASHBOARD_ADMIN_PASSCODE || '').trim();
  if (envPasscode) {
    return { mode: 'env', needsSetup: false };
  }
  try {
    const raw = await fs.readFile(ADMIN_AUTH_FILE, 'utf8');
    const parsed = JSON.parse(raw);
    if (parsed && parsed.salt && parsed.hash) {
      return { mode: 'claimed', needsSetup: false, record: parsed };
    }
  } catch {
    // Not yet claimed
  }
  return { mode: 'unclaimed', needsSetup: true };
}

async function requireAdminAuth(req, res, next) {
  const session = verifyToken(req.headers.authorization);
  if (!session) {
    return res.status(401).json({ error: 'Authentication required' });
  }
  return next();
}

function isSafeHttpsUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || '').trim());
    if (parsed.protocol !== 'https:' || !parsed.hostname) return false;
    const host = parsed.hostname.toLowerCase();
    if (
      host === 'localhost' ||
      host === '127.0.0.1' ||
      host === '0.0.0.0' ||
      host === '::1' ||
      host.startsWith('10.') ||
      host.startsWith('192.168.') ||
      /^172\.(1[6-9]|2\d|3[01])\./.test(host) ||
      host.startsWith('169.254.')
    ) {
      return false;
    }
    if (parsed.username || parsed.password) return false;
    return true;
  } catch {
    return false;
  }
}

async function buildDashboardState() {
  const [videosDoc, batchesDoc, queueDoc, quotaDoc, systemDoc, libraryDoc] = await Promise.all([
    readDataFile('videos.json', { videos: [] }),
    readDataFile('batches.json', { next_batch_number: 1, batches: [] }),
    readDataFile('queue.json', { current_batch_number: null, pending_video_ids: [] }),
    readDataFile('quota.json', {
      quota_window_pt_date: null,
      units_used_today: 0,
      configured_daily_limit: null,
      requests_today: 0,
      quota_exhausted: false,
      exhausted_at: null,
      reset_at: null,
      last_quota_error: null,
    }),
    readDataFile('system_state.json', {
      paused: false,
      pause_reason: null,
      last_workflow_execution: null,
      last_workflow_name: null,
      last_workflow_status: 'idle',
      last_error: null,
      next_scheduled_execution: null,
      recent_logs: [],
    }),
    readDataFile('library.json', { libraryName: 'Retina Study Library', courses: [] }),
  ]);

  const videos = Array.isArray(videosDoc.videos) ? videosDoc.videos : [];
  const batches = Array.isArray(batchesDoc.batches) ? batchesDoc.batches : [];

  const counts = {};
  for (const v of videos) {
    const st = v.processing_status || 'PENDING';
    counts[st] = (counts[st] || 0) + 1;
  }

  const publishedCount = counts.PUBLISHED || 0;
  const failedCount = counts.FAILED || 0;
  const skippedCount = counts.SKIPPED || 0;
  const pendingCount =
    (counts.PENDING || 0) +
    (counts.COLLECTED || 0) +
    (counts.DOWNLOADING || 0) +
    (counts.DOWNLOADED || 0) +
    (counts.UPLOADING || 0) +
    (counts.WAITING_FOR_QUOTA || 0);
  const completedBatches = batches.filter((b) => b.status === 'COMPLETED').length;

  const envDailyLimit = process.env.YOUTUBE_DAILY_QUOTA_UNITS ? Number(process.env.YOUTUBE_DAILY_QUOTA_UNITS) : null;
  const effectiveQuotaLimit = quotaDoc.configured_daily_limit ?? envDailyLimit;

  return {
    overview: {
      total_collected: videos.length,
      total_processed: publishedCount + failedCount + skippedCount,
      total_published: publishedCount,
      pending: pendingCount,
      failed: failedCount,
      waiting_for_quota: counts.WAITING_FOR_QUOTA || 0,
      current_batch: queueDoc.current_batch_number ?? null,
      completed_batches: completedBatches,
      total_batches: batches.length,
    },
    batches,
    videos,
    queue: queueDoc,
    quota: {
      ...quotaDoc,
      configured_daily_limit: effectiveQuotaLimit,
    },
    system_state: systemDoc,
    integrations: {
      github_actions_configured: Boolean(process.env.GITHUB_TOKEN && process.env.GITHUB_REPOSITORY),
      github_repository: process.env.GITHUB_REPOSITORY || null,
      lsm_configured: Boolean(process.env.LSM_COURSE_CATALOG_URL || process.env.LSM_BASE_URL),
      youtube_oauth_configured: Boolean(
        process.env.GOOGLE_CLIENT_ID && process.env.GOOGLE_CLIENT_SECRET && process.env.GOOGLE_REFRESH_TOKEN
      ),
      library_courses_count: Array.isArray(libraryDoc.courses) ? libraryDoc.courses.length : 0,
    },
  };
}

async function appendSystemEvent(workflowName, status, message, error = null) {
  const state = await readDataFile('system_state.json', {
    paused: false,
    pause_reason: null,
    recent_logs: [],
  });
  const now = new Date().toISOString();
  state.last_workflow_execution = now;
  state.last_workflow_name = workflowName;
  state.last_workflow_status = status;
  state.last_error = error;
  state.updated_at = now;
  const logs = Array.isArray(state.recent_logs) ? state.recent_logs : [];
  logs.unshift({ timestamp: now, workflow: workflowName, status, message, error });
  state.recent_logs = logs.slice(0, 100);
  await writeDataFileAtomic('system_state.json', state);
  return state;
}

async function dispatchGitHubWorkflow(workflowFile, inputs = {}) {
  const token = (process.env.GITHUB_TOKEN || '').trim();
  const repo = (process.env.GITHUB_REPOSITORY || '').trim();
  if (!token || !repo || !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo)) {
    return {
      dispatched: false,
      reason: 'GITHUB_TOKEN and GITHUB_REPOSITORY must be configured on the server to dispatch remote workflows.',
    };
  }
  const ref = (process.env.GITHUB_REF_NAME || 'main').trim();
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${encodeURIComponent(workflowFile)}/dispatches`;
  const resp = await fetch(url, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'Content-Type': 'application/json',
      'User-Agent': 'Retina-Study-Library-Dashboard',
    },
    body: JSON.stringify({ ref, inputs }),
  });

  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(`GitHub Actions dispatch failed (${resp.status}): ${errText.slice(0, 200)}`);
  }
  return { dispatched: true, workflow: workflowFile, ref };
}

async function runPythonCli(args) {
  try {
    const { stdout } = await execFileAsync('python3', ['-m', 'src.main', ...args], {
      cwd: __dirname,
      timeout: 30000,
    });
    return safeJsonParse(stdout.trim(), { raw: stdout.trim() });
  } catch (err) {
    throw new Error(err?.stderr || err?.message || 'Python CLI execution failed');
  }
}

// --- Static site routes ---
app.use('/data', express.static(DATA_DIR, { dotfiles: 'ignore' }));
app.use('/dashboard', express.static(path.join(__dirname, 'dashboard'), { dotfiles: 'ignore' }));

// --- Auth endpoints for Dashboard Controls ---
app.get('/api/automation/auth/status', async (_req, res) => {
  const cfg = await getAuthConfigState();
  const session = verifyToken(_req.headers.authorization);
  res.json({
    needsSetup: cfg.needsSetup,
    authenticated: Boolean(session),
    mode: cfg.mode,
  });
});

app.post('/api/automation/auth/setup', async (req, res) => {
  const cfg = await getAuthConfigState();
  if (!cfg.needsSetup) {
    return res.status(409).json({ error: 'Admin passcode is already configured.' });
  }
  const passcode = typeof req.body?.passcode === 'string' ? req.body.passcode.trim() : '';
  if (passcode.length < 8) {
    return res.status(400).json({ error: 'Passcode must be at least 8 characters.' });
  }
  const { salt, hash } = hashPasscode(passcode);
  await fs.mkdir(DATA_DIR, { recursive: true });
  await fs.writeFile(
    ADMIN_AUTH_FILE,
    JSON.stringify({ salt, hash, created_at: new Date().toISOString() }, null, 2),
    { encoding: 'utf8', mode: 0o600 }
  );
  const token = signToken('admin');
  return res.json({ authenticated: true, token });
});

app.post('/api/automation/auth/login', async (req, res) => {
  const cfg = await getAuthConfigState();
  if (cfg.needsSetup) {
    return res.status(409).json({ error: 'Admin passcode must be claimed first.' });
  }
  const passcode = typeof req.body?.passcode === 'string' ? req.body.passcode : '';
  let valid = false;
  if (cfg.mode === 'env') {
    const expected = Buffer.from(process.env.DASHBOARD_ADMIN_PASSCODE || '', 'utf8');
    const provided = Buffer.from(passcode, 'utf8');
    valid = expected.length > 0 && expected.length === provided.length && crypto.timingSafeEqual(expected, provided);
  } else if (cfg.record) {
    valid = verifyScrypt(passcode, cfg.record.salt, cfg.record.hash);
  }
  if (!valid) {
    return res.status(401).json({ error: 'Invalid admin passcode.' });
  }
  return res.json({ authenticated: true, token: signToken('admin') });
});

// --- Automation Read Endpoint ---
app.get('/api/automation/state', async (_req, res) => {
  try {
    const state = await buildDashboardState();
    res.json(state);
  } catch (err) {
    res.status(500).json({ error: err?.message || 'Failed to read automation state' });
  }
});

// --- Automation Protected Control Endpoints ---
app.post('/api/automation/control', requireAdminAuth, async (req, res) => {
  const action = String(req.body?.action || '').trim();
  const allowedActions = new Set([
    'start',
    'pause',
    'resume',
    'retry-failed',
    'collect',
    'run-next-batch',
    'check-quota',
    'publish-website',
  ]);
  if (!allowedActions.has(action)) {
    return res.status(400).json({ error: 'Unsupported automation action.' });
  }

  try {
    if (action === 'pause') {
      const state = await readDataFile('system_state.json', { paused: false, recent_logs: [] });
      state.paused = true;
      state.pause_reason = String(req.body?.reason || 'Paused from dashboard').slice(0, 200);
      await writeDataFileAtomic('system_state.json', state);
      await appendSystemEvent('dashboard_control', 'paused', state.pause_reason);
      return res.json({ ok: true, action, state: await buildDashboardState() });
    }

    if (action === 'resume' || action === 'start') {
      const state = await readDataFile('system_state.json', { paused: false, recent_logs: [] });
      state.paused = false;
      state.pause_reason = null;
      await writeDataFileAtomic('system_state.json', state);
      await appendSystemEvent('dashboard_control', 'resumed', 'Automation resumed from dashboard.');
      let dispatchResult = null;
      if (action === 'start') {
        dispatchResult = await dispatchGitHubWorkflow('process-batch.yml');
      }
      return res.json({ ok: true, action, dispatch: dispatchResult, state: await buildDashboardState() });
    }

    if (action === 'retry-failed') {
      const videosDoc = await readDataFile('videos.json', { version: 1, videos: [] });
      let requeued = 0;
      const nowIso = new Date().toISOString();
      videosDoc.videos = (videosDoc.videos || []).map((v) => {
        if (v.processing_status === 'FAILED') {
          requeued += 1;
          return {
            ...v,
            processing_status: 'PENDING',
            next_retry_at: null,
            last_error: null,
            retry_count: Number(v.retry_count || 0) >= 3 ? 2 : Number(v.retry_count || 0),
            updated_at: nowIso,
          };
        }
        return v;
      });
      videosDoc.updated_at = nowIso;
      await writeDataFileAtomic('videos.json', videosDoc);
      await appendSystemEvent('retry_failed', 'completed', `Requeued ${requeued} failed video(s).`);
      const dispatch = await dispatchGitHubWorkflow('retry-failed.yml');
      return res.json({ ok: true, action, requeued, dispatch, state: await buildDashboardState() });
    }

    if (action === 'collect') {
      const dispatch = await dispatchGitHubWorkflow('collect-links.yml');
      if (!dispatch.dispatched) {
        // Attempt local Python collector only if LSM config exists; never fabricate links
        if (process.env.LSM_COURSE_CATALOG_URL) {
          const result = await runPythonCli(['collect']);
          return res.json({ ok: true, action, localResult: result, dispatch, state: await buildDashboardState() });
        }
        await appendSystemEvent('collect_links', 'waiting_config', dispatch.reason);
        return res.status(200).json({ ok: false, action, message: dispatch.reason, dispatch, state: await buildDashboardState() });
      }
      await appendSystemEvent('collect_links', 'dispatched', 'Triggered collect-links.yml on GitHub Actions.');
      return res.json({ ok: true, action, dispatch, state: await buildDashboardState() });
    }

    if (action === 'run-next-batch') {
      const dispatch = await dispatchGitHubWorkflow('process-batch.yml');
      if (dispatch.dispatched) {
        await appendSystemEvent('process_batch', 'dispatched', 'Triggered process-batch.yml on GitHub Actions.');
      } else {
        await appendSystemEvent('process_batch', 'waiting_config', dispatch.reason);
      }
      return res.json({ ok: dispatch.dispatched, action, dispatch, state: await buildDashboardState() });
    }

    if (action === 'check-quota') {
      const dispatch = await dispatchGitHubWorkflow('quota-monitor.yml');
      const result = await runPythonCli(['check-quota']).catch(() => null);
      return res.json({ ok: true, action, localResult: result, dispatch, state: await buildDashboardState() });
    }

    if (action === 'publish-website') {
      const result = await runPythonCli(['publish-website']).catch(() => null);
      const dispatch = await dispatchGitHubWorkflow('publish-website.yml');
      return res.json({ ok: true, action, localResult: result, dispatch, state: await buildDashboardState() });
    }
  } catch (err) {
    await appendSystemEvent(action, 'failed', `Action ${action} failed.`, err?.message || 'Error');
    return res.status(500).json({ error: err?.message || 'Automation action failed' });
  }
});

// --- Authorized Manifest Ingestion (batches into 9-video batches) ---
app.post('/api/automation/ingest', requireAdminAuth, async (req, res) => {
  const entries = Array.isArray(req.body?.lessons) ? req.body.lessons : [];
  if (!entries.length || entries.length > 200) {
    return res.status(400).json({ error: 'Provide between 1 and 200 authorized lesson items.' });
  }

  for (const item of entries) {
    if (!item || typeof item.title !== 'string' || !item.title.trim() || !isSafeHttpsUrl(item.url)) {
      return res.status(400).json({
        error: 'Each lesson item must include a title and an authorized HTTPS URL (non-private host).',
      });
    }
  }

  const tmpManifest = path.join(DATA_DIR, `.manifest-${crypto.randomBytes(6).toString('hex')}.json`);
  try {
    await fs.writeFile(
      tmpManifest,
      JSON.stringify(
        entries.map((item, idx) => ({
          course_id: item.course_id || 'medical-admission-2026',
          course_title: item.course_title || 'মেডিকেল এ্যাডমিশন প্রোগ্রাম - ২০২৬ (অফলাইন ও অনলাইন)',
          subject_id: item.subject_id || 'biology',
          subject_name: item.subject_name || 'Biology',
          chapter_id: item.chapter_id || 'imported-batch',
          chapter_title: item.chapter_title || 'Imported Lessons',
          lesson_title: item.title.trim(),
          lesson_order: Number(item.lesson_order) || idx + 1,
          original_url: item.url.trim(),
          allow_query_params: false,
        })),
        null,
        2
      ),
      'utf8'
    );
    const collectResult = await runPythonCli(['collect', '--manifest', tmpManifest]);
    const batchResult = await runPythonCli(['create-batch']);
    return res.json({
      ok: true,
      collectResult,
      batchResult,
      state: await buildDashboardState(),
    });
  } catch (err) {
    return res.status(500).json({ error: err?.message || 'Failed to ingest manifest' });
  } finally {
    await fs.unlink(tmpManifest).catch(() => {});
  }
});

// --- Primary Study Library Routes ---
app.get(['/', '/index.html'], (_req, res) => {
  res.sendFile(path.join(__dirname, 'index.html'));
});

app.get(['/dashboard', '/dashboard/'], (_req, res) => {
  res.sendFile(path.join(__dirname, 'dashboard', 'index.html'));
});

app.get('*', (_req, res) => {
  res.sendFile(path.join(__dirname, 'index.html'));
});

app.listen(PORT, HOST, () => {
  console.log(`Retina Study Library server listening on http://${HOST}:${PORT}`);
});
