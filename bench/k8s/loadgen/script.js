// Open-model load: requests arrive at a constant rate, whether or not the
// server keeps up, like independent users do. Each request is one of the
// request types below, chosen at random with the weights in MIX.
//
// Environment: TARGET (base URL), RATE (requests/s), DURATION (e.g. 60s),
// MIX (JSON weights), MAX_VUS, NO_REUSE.

import http from 'k6/http';
import { open as openFile, SeekMode } from 'k6/experimental/fs';

const TARGET = __ENV.TARGET;
const RATE = Number(__ENV.RATE || 10);
const DURATION = __ENV.DURATION || '60s';
const MIX = JSON.parse(__ENV.MIX || '{"read": 40, "comment": 35, "profile": 15, "document": 10}');
// Concurrent requests; far more than needed while the server keeps up.
const MAX_VUS = Number(__ENV.MAX_VUS || Math.max(200, RATE * 3));
const KINDS = Object.keys(MIX);

const manifest = JSON.parse(open('/bodies/manifest.json'));
// k6/experimental/fs loads each file once and shares it between VUs.
const files = {};
for (const kind of KINDS) {
    for (const body of manifest[kind] || []) {
        files[body.file] = await openFile(`/bodies/${body.file}`);
    }
}

export const options = {
    discardResponseBodies: true,
    // A new TCP connection per request (for measuring the round-trip time).
    noConnectionReuse: __ENV.NO_REUSE === '1',
    scenarios: {
        load: {
            executor: 'constant-arrival-rate',
            rate: RATE,
            timeUnit: '1s',
            duration: DURATION,
            preAllocatedVUs: Math.min(MAX_VUS, Math.max(50, RATE)),
            maxVUs: MAX_VUS,
            gracefulStop: '120s',
        },
    },
    summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
    // Thresholds that always pass, so that the summary has per-kind metrics.
    thresholds: Object.fromEntries(
        KINDS.flatMap((kind) => [
            [`http_req_duration{kind:${kind}}`, ['max>=0']],
            [`http_req_waiting{kind:${kind}}`, ['max>=0']],
            [`http_req_sending{kind:${kind}}`, ['max>=0']],
            [`http_req_failed{kind:${kind}}`, ['rate>=0']],
            [`http_reqs{kind:${kind}}`, ['count>=0']],
        ]),
    ),
};

http.setResponseCallback(http.expectedStatuses(200, 201));

const totalWeight = KINDS.reduce((sum, kind) => sum + MIX[kind], 0);

function pickKind() {
    let r = Math.random() * totalWeight;
    for (const kind of KINDS) {
        r -= MIX[kind];
        if (r < 0) return kind;
    }
    return KINDS[KINDS.length - 1];
}

function randInt(n) {
    return Math.floor(Math.random() * n);
}

async function readBody(entry) {
    const file = files[entry.file];
    await file.seek(0, SeekMode.Start);
    const buffer = new Uint8Array(entry.size);
    let offset = 0;
    while (offset < entry.size) {
        const n = await file.read(buffer.subarray(offset));
        if (n === null) throw new Error(`short read: ${entry.file}`);
        offset += n;
    }
    return buffer.buffer;
}

export default async function () {
    const kind = pickKind();
    const params = {
        headers: { Authorization: `Bearer token-${randInt(manifest.users)}` },
        tags: { kind, name: kind },
        timeout: '180s',
    };
    if (kind === 'read') {
        http.get(`${TARGET}/api/documents/doc-${randInt(manifest.documents)}`, params);
        return;
    }
    const bodies = manifest[kind];
    const entry = bodies[randInt(bodies.length)];
    params.headers['Content-Type'] = entry.content_type;
    http.request(entry.method, `${TARGET}${entry.path}`, await readBody(entry), params);
}

export function handleSummary(data) {
    const summary = { metrics: data.metrics, state: data.state, options: { RATE, DURATION, MIX } };
    return { stdout: `\n@@SUMMARY@@${JSON.stringify(summary)}\n` };
}
