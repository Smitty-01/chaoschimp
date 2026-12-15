import http from 'k6/http';
import exec from 'k6/execution';
import { Trend } from 'k6/metrics';

const search = new Trend('search_outcome');
const health = new Trend('proxy_health');
const experiment = __ENV.LAB_EXPERIMENT === '1';
const skipHealth = __ENV.LAB_HEALTH_SOURCE === 'none';
const targetUrl = __ENV.LAB_TARGET_URL || 'http://proxy:8080/flights?origin=BOM&destination=DEL';
const seconds = experiment ? 310 : 60;
const poll = experiment ? 1 : 5;
const arrival = {executor:'constant-arrival-rate', duration:seconds+'s', gracefulStop:'3s'};
const scenarios = {
  traffic: {...arrival, rate:20, timeUnit:'1s', preAllocatedVUs:45, exec:'probe'},
};
if (!skipHealth) {
  scenarios.sampler = {...arrival, rate:1, timeUnit:poll+'s', preAllocatedVUs:5, exec:'sample'};
}
export const options = {
  scenarios,
  maxRedirects: 0,
  dns: {ttl:'1s'},
  thresholds: {dropped_iterations:['count==0']},
  ...(__ENV.LAB_HOSTS ? {hosts: JSON.parse(__ENV.LAB_HOSTS)} : {}),
};

function identity() {
  return {slot:String(exec.scenario.iterationInTest), start:String(exec.scenario.startTime),
          actual:String(Date.now())};
}

export function probe() {
  // k6 may dispatch a final iteration exactly at the exclusive end.
  if (exec.scenario.iterationInTest >= seconds*20) return;
  const tags = identity();
  const r = http.get(targetUrl, {timeout:'2s'});
  let result = r.error_code === 1050 ? 'timeout' : 'http_error';
  if (r.status === 200) {
    result = 'invalid_body';
    try {
      const flights = r.json().flights;
      if (Array.isArray(flights) && flights.some(f => f.id === 'LAB101' &&
          f.origin === 'BOM' && f.destination === 'DEL')) result = 'ok';
    } catch (_) { /* Invalid JSON is a known failed search. */ }
  }
  search.add(r.timings.duration, {...tags, result, replica:r.headers['X-Replica'] || 'unknown'});
}

export function sample() {
  if (exec.scenario.iterationInTest >= seconds/poll) return;
  const tags = identity();
  const r = http.get('http://proxy:8404/stats;csv', {timeout:'2s'});
  const rows = (r.body || '').split('\n').map(line => line.split(','));
  const servers = rows.filter(row => row[0] === 'flights' && ['a','b','c'].includes(row[1]));
  const ids = servers.filter(row => row[17] === 'UP').map(row => row[1]).sort();
  let known = r.status === 200 && servers.length === 3;
  const members = {};
  if (experiment && known) {
    for (const id of ids) {
      const ready = http.get('http://flight-'+id+':8000/health/ready', {timeout:'400ms'});
      try {
        if (ready.status === 200 && ready.json().replica) members[id] = ready.json().replica;
        else if (ready.status !== 0 && ready.status !== 503) known = false;
      } catch (_) { known = false; }
    }
  }
  health.add(ids.length, {...tags, ids:ids.join('') || 'none', members:JSON.stringify(members),
    known:String(known)});
}
