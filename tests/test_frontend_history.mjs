import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../src/pluto_monitor/web/static/app.js", import.meta.url), "utf8");
new vm.Script(source);
const globalBlock = source.slice(source.indexOf("const powerHistory ="), source.indexOf("function colorForGroup"));
const resetBlock = source.slice(source.indexOf("function resetHistory("), source.indexOf("function renderConnectedRadios("));
const historyBlock = source.slice(source.indexOf("function pushHistory("), source.indexOf("function renderLegend("));
const context = vm.createContext({ colorForGroup: () => "#56B4E9" });
vm.runInContext("const MAX_HISTORY_POINTS = 120;" + globalBlock + resetBlock + historyBlock, context);
function run(code) { return vm.runInContext(code, context); }
run('updateHistories({session_id:"one",groups:{A:{sequence:1,timestamp:10,mean_power_db:1,mean_noise_db:0}}})');
run('updateHistories({session_id:"one",groups:{A:{sequence:1,timestamp:10,mean_power_db:1,mean_noise_db:0}}})');
assert.equal(run("powerHistory.A.length"), 1, "Duplicate WebSocket pushes must not add samples");
run('updateHistories({session_id:"one",groups:{A:{sequence:1,timestamp:10,mean_power_db:1,mean_noise_db:0},B:{sequence:1,timestamp:10.2,mean_power_db:2,mean_noise_db:null}}})');
assert.equal(run("powerHistory.A.length"), 1);
assert.equal(run("powerHistory.B.length"), 1);
assert.equal(run("noiseHistory.B[0].value"), null, "Invalid estimates must create gaps");
assert.ok(Math.abs(run("powerHistory.B[0].t") - 0.2) < 1e-8);
run('updateHistories({session_id:"two",groups:{A:{sequence:1,timestamp:20,mean_power_db:5,mean_noise_db:1}}})');
assert.equal(run("powerHistory.A.length"), 1);
assert.equal(run("Object.keys(powerHistory).length"), 1, "New session clears old groups");
const labels = [];
const ctx = { clearRect(){}, fillText(text){ labels.push(text); }, beginPath(){},
              moveTo(){}, lineTo(){}, stroke(){}, arc(){}, fill(){} };
context.canvas = {id:"power",width:600,height:220,getContext:()=>ctx};
run("drawChart(canvas,powerHistory)");
assert.ok(labels.includes("Elapsed time (s)"));
assert.ok(run('chartRanges.get("power").max-chartRanges.get("power").min') >= 20);
// Multiple access: per-user window, lost frames, sum rate and minimum user.
run("resetHistory()");
const radio = (user, ok, header, thr, snr) =>
  `{serial:"s${user}",user:${user},frame_ok:${ok},header_ok:${header},throughput_bps:${thr},snr_db:${snr},ber:0.01,ber_coded:0}`;
run(`updateHistories({session_id:"mu",groups:{A:{timestamp:1,radios:[${radio(1, 1, 1, 400000, 12)}]},B:{timestamp:1,radios:[${radio(2, 1, 1, 400000, 6)}]}}})`);
run(`updateHistories({session_id:"mu",groups:{A:{timestamp:2,radios:[${radio(1, 1, 1, 400000, 14)}]},B:{timestamp:2,radios:[${radio(2, 0, 0, 0, null)}]}}})`);
run(`updateHistories({session_id:"mu",groups:{A:{timestamp:2,radios:[${radio(1, 1, 1, 400000, 14)}]},B:{timestamp:3,radios:[${radio(2, null, null, null, null)}]}}})`);
const summary = run("summarizeUsers()");
assert.equal(JSON.stringify(summary.users.map(u => u.user)), "[1,2]");
assert.equal(summary.users[0].frames, 2, "Repeated snapshots must not add frames");
assert.ok(Math.abs(summary.users[1].passRate - 1 / 3) < 1e-9, "Missing frames count as lost");
assert.ok(Math.abs(summary.users[1].throughput - 400000 / 3) < 1e-6);
assert.equal(summary.users[1].snr, 6, "Missing SNR is not a zero");
assert.ok(Math.abs(summary.sumRate - 400000 * 4 / 3) < 1e-6);
assert.equal(summary.minUserNumber, 2);
assert.equal(summary.users[1].radios[0].state, "missed");
assert.equal(run('frameState({frame_ok:0,header_ok:0})'), "unidentified");
assert.equal(run('frameState({frame_ok:0,header_ok:1})'), "crc");
assert.equal(run('userHistory["Sum rate"].length'), 3);
run('updateHistories({session_id:"mu",groups:{A:{timestamp:4,radios:[{serial:"x",power_db:1}]}}})');
assert.equal(run('userHistory["Sum rate"].length'), 3, "Single-user modes add no user history");
// Constellation: last frames per radio, empty frame when nothing was detected.
run(`updateHistories({session_id:"c",groups:{A:{timestamp:1,radios:[{serial:"s",constellation:[[0.7,0.7]],evm_pct:5}]}}})`);
run(`updateHistories({session_id:"c",groups:{A:{timestamp:2,radios:[{serial:"s"}]}}})`);
assert.equal(run('constellationFrames.get("A/s").frames.length'), 2);
assert.equal(run('constellationFrames.get("A/s").frames[1].length'), 0);
for (let t = 3; t < 8; t++) run(`updateHistories({session_id:"c",groups:{A:{timestamp:${t},radios:[{serial:"s",constellation:[[1,0]]}]}}})`);
assert.equal(run('constellationFrames.get("A/s").frames.length'), 3);
assert.equal(run('idealConstellation("TDMA-16QAM").length'), 16);
assert.equal(run('idealConstellation("OFDM-QPSK").length'), 4);
assert.equal(run('idealConstellation("SineWave").length'), 0);
console.log("PASS: multiple-access window, lost frames, sum rate and minimum user");
console.log("PASS: frontend syntax, deduplication per group, timestamps, null gaps, session reset and chart axes");
