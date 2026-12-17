// DataCore load test (Phase 14e). Run by deployment/release/checks.sh with k6 in a container
// on the production stack's proxy network, straight at the web proxy (nginx → API), so it
// measures the application and not Traefik's per-client rate limit (checked separately).
//
// Scenarios (one API process with 1 CPU, as compose.prod.yaml runs it):
//   typical  15 reads a second for 40 s: a team using the UI at the same time
//   peak     50 reads a second for 30 s right after: a burst well above normal use
//   jobs     2 connection tests a second through the worker queue the whole time (the smoke
//            allowlist refuses the host, so each is a full API → Redis → worker → database →
//            API round trip)
// Each read is one GET picked at random from PATHS; p95 is reported per endpoint.
// Inputs (env): BASE, COOKIE, CSRF, ENV_ID, EP_ID, ORIGIN. Output: summary JSON in OUT.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Trend } from 'k6/metrics';

const BASE = __ENV.BASE;
const H = { headers: { cookie: __ENV.COOKIE } };
const W = { headers: { cookie: __ENV.COOKIE, 'x-csrf-token': __ENV.CSRF, origin: __ENV.ORIGIN } };
const roundtrip = new Trend('job_roundtrip', true);

const PATHS = ['/api/auth/me', '/api/environments', `/api/environments/${__ENV.ENV_ID}`,
  '/api/audit/events?limit=50', '/api/monitoring/jobs'];
const NAMES = PATHS.map((p) => p.split('?')[0].replace(__ENV.ENV_ID, '{id}'));
const perName = {};
for (const n of NAMES) perName[`http_req_duration{name:${n}}`] = ['p(95)<60000'];  // reported, not judged

export const options = {
  scenarios: {
    typical: { executor: 'constant-arrival-rate', exec: 'read', rate: 15, timeUnit: '1s', duration: '40s',
      preAllocatedVUs: 20, maxVUs: 100 },
    peak: { executor: 'constant-arrival-rate', exec: 'read', rate: 50, timeUnit: '1s', duration: '30s',
      startTime: '40s', preAllocatedVUs: 60, maxVUs: 200 },
    jobs: { executor: 'constant-arrival-rate', exec: 'jobs', rate: 2, timeUnit: '1s', duration: '70s',
      preAllocatedVUs: 20, maxVUs: 60 },
  },
  thresholds: Object.assign({
    'http_req_failed': ['rate<0.01'],
    'http_req_duration{scenario:typical}': ['p(95)<300'],
    'http_req_duration{scenario:peak}': ['p(95)<1000'],
    'job_roundtrip': ['p(95)<5000'],
    'checks': ['rate>0.99'],
  }, perName),
};

export function read() {
  const i = Math.floor(Math.random() * PATHS.length);
  const r = http.get(BASE + PATHS[i], Object.assign({ tags: { name: NAMES[i] } }, H));
  check(r, { 'read 200': (x) => x.status === 200 });
}

export function jobs() {
  const start = Date.now();
  const r = http.post(`${BASE}/api/endpoints/${__ENV.EP_ID}/test`, null, W);
  if (!check(r, { 'test queued': (x) => x.status === 202 || x.status === 200 })) return;
  const id = r.json('id');
  for (let i = 0; i < 100; i++) {
    sleep(0.2);
    const j = http.get(`${BASE}/api/jobs/${id}`, Object.assign({ tags: { name: '/api/jobs/{id}' } }, H));
    const state = j.status === 200 ? j.json('state') : '';
    if (state === 'succeeded' || state === 'failed') {
      check(j, { 'job succeeded': () => state === 'succeeded' });
      roundtrip.add(Date.now() - start);
      return;
    }
  }
  check(null, { 'job finished within 20 s': () => false });
}

export function handleSummary(data) {
  const m = data.metrics;
  const v = (name, q) => (m[name] && m[name].values[q] !== undefined ? m[name].values[q].toFixed(0) : 'n/a');
  let out = `typical (15/s): p95 ${v('http_req_duration{scenario:typical}', 'p(95)')} ms; ` +
    `peak (50/s): p95 ${v('http_req_duration{scenario:peak}', 'p(95)')} ms, max ${v('http_req_duration{scenario:peak}', 'max')} ms; ` +
    `failed ${(m.http_req_failed.values.rate * 100).toFixed(2)}% of ${m.http_reqs.values.count}; ` +
    `job round trip p95 ${v('job_roundtrip', 'p(95)')} ms\n`;
  for (const n of NAMES) out += `  ${n}: p95 ${v(`http_req_duration{name:${n}}`, 'p(95)')} ms\n`;
  return { stdout: out, [__ENV.OUT]: JSON.stringify(data, null, 1) };
}
