// k6 load test for the streaming AI-summary endpoint (server-sent events).
//
//   k6 run perf/summary-stream.k6.js                       (app on localhost:3100)
//   BASE_URL=https://careflow.dev.example k6 run perf/summary-stream.k6.js
//
// What matters for a streamed LLM-style response is not only total latency:
//   time to first token  ≈ http_req_waiting (headers + first bytes arrive)
//   full stream duration = http_req_duration
//   completeness         = the stream ends with a "done" event
// Thresholds make this a pass/fail gate, so it can run in a nightly job.
import http from "k6/http";
import { check } from "k6";
import { Trend, Rate } from "k6/metrics";
import crypto from "k6/crypto";
import encoding from "k6/encoding";

const BASE = __ENV.BASE_URL || "http://localhost:3100";
const PASSWORD = __ENV.CAREFLOW_DEMO_PASSWORD || "careflow-demo";
const ttft = new Trend("summary_time_to_first_token", true);
const complete = new Rate("summary_stream_complete");

export const options = {
  scenarios: {
    ramp: {
      executor: "ramping-vus",
      startVUs: 1,
      stages: [
        { duration: "20s", target: 20 },
        { duration: "40s", target: 20 },
        { duration: "10s", target: 0 },
      ],
    },
  },
  thresholds: {
    summary_time_to_first_token: ["p(95)<300"],
    http_req_duration: ["p(95)<2000"],
    summary_stream_complete: ["rate>0.99"],
    http_req_failed: ["rate<0.01"],
  },
};

function token() {
  const verifier = encoding.b64encode(crypto.randomBytes(32), "rawurl");
  const challenge = encoding.b64encode(crypto.sha256(verifier, "binary"), "rawurl");
  const redirect = "http://localhost/qa-callback";
  const login = http.post(`${BASE}/idp/login`, {
    response_type: "code", client_id: "careflow-qa", redirect_uri: redirect, scope: "openid requests:read requests:write",
    state: "k6", code_challenge: challenge, code_challenge_method: "S256", username: "alex.member", password: PASSWORD,
  }, { redirects: 0 });
  const code = /code=([^&]+)/.exec(login.headers.Location)[1];
  const res = http.post(`${BASE}/idp/token`, { grant_type: "authorization_code", code, client_id: "careflow-qa", redirect_uri: redirect, code_verifier: verifier });
  return res.json("access_token");
}

export function setup() {
  const access = token();
  const headers = { Authorization: `Bearer ${access}`, "Content-Type": "application/json" };
  const ids = [];
  for (let i = 0; i < 10; i++) {
    const r = http.post(`${BASE}/api/requests`, JSON.stringify({ procedureCode: "CT-HEAD", estimatedCost: 500 + i, urgency: "routine", clinicalNote: "Synthetic load-test note." }), { headers });
    ids.push(r.json("id"));
  }
  return { access, ids };
}

export default function (data) {
  const id = data.ids[Math.floor(Math.random() * data.ids.length)];
  const res = http.get(`${BASE}/api/requests/${id}/summary`, { headers: { Authorization: `Bearer ${data.access}` }, tags: { name: "summary-stream" } });
  ttft.add(res.timings.waiting);
  const done = res.status === 200 && res.body.includes("event: done");
  complete.add(done);
  check(res, { "200": (r) => r.status === 200, "is SSE": (r) => (r.headers["Content-Type"] || "").includes("text/event-stream"), "stream completed": () => done });
}
