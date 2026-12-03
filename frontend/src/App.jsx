import React, { useCallback, useEffect, useState } from 'react';

const LABEL = {
  steps: 'Schritte', distance: 'Distanz', calories: 'Kalorien', floors: 'Etagen',
  heart_rate: 'Herzfrequenz', resting_heart_rate: 'Ruhepuls', spo2: 'SpO₂',
  stress: 'Stress', sleep_total: 'Schlaf gesamt', sleep_deep: 'Tiefschlaf',
  sleep_light: 'Leichtschlaf', sleep_rem: 'REM-Schlaf', sleep_awake: 'Wach',
  battery: 'Akku', weight: 'Gewicht', body_fat: 'Körperfett', vo2max: 'VO₂max',
  body_temperature: 'Temperatur',
};
const UNIT = {
  distance: 'm', calories: 'kcal', floors: '', sleep_total: 'min', sleep_deep: 'min',
  sleep_light: 'min', sleep_rem: 'min', sleep_awake: 'min', heart_rate: 'bpm',
  resting_heart_rate: 'bpm', spo2: '%', stress: '', battery: '%', weight: 'kg',
  body_fat: '%', vo2max: 'ml/kg/min', body_temperature: '°C',
};
const ORDER = ['steps', 'distance', 'calories', 'floors', 'heart_rate', 'resting_heart_rate',
  'spo2', 'stress', 'sleep_total', 'sleep_deep', 'sleep_light', 'sleep_rem', 'sleep_awake',
  'battery', 'weight', 'body_fat', 'vo2max'];

const fmt = (v) =>
  v === null || v === undefined ? '–' : Number(v).toLocaleString('de-DE', { maximumFractionDigits: 1 });
const shortTime = (iso) => {
  if (!iso) return '';
  const d = new Date(iso);
  return isNaN(d) ? '' : d.toLocaleString('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
};

const TOKEN = (typeof window !== 'undefined' && window.__MBB_TOKEN__) || '';

async function api(path, opts) {
  const r = await fetch(path, {
    ...opts,
    headers: { ...(opts && opts.headers), ...(TOKEN ? { 'X-Token': TOKEN } : {}) },
  });
  const text = await r.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!r.ok) throw new Error((data && data.error) || `HTTP ${r.status}`);
  return data;
}

/* -------------------------------------------------------------- Sparkline */
function Spark({ points, unit, height = 120, color = 'var(--lime)' }) {
  if (!points || points.length < 2) {
    return (
      <div className="empty" style={{padding: 12}}>
        {points && points.length === 1 ? 'nur ein Wert' : 'zu wenig Daten'}
      </div>
    );
  }
  const vals = points.map((p) => Number(p.value)).filter((v) => !isNaN(v));
  if (vals.length < 2) return <div className="empty" style={{padding: 12}}>keine Zahlen</div>;
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = max - min || 1;
  const W = 640, H = height, P = 8;
  const xy = vals.map((v, i) => {
    const x = P + (i * (W - 2 * P)) / (vals.length - 1);
    const y = H - P - ((v - min) / span) * (H - 2 * P);
    return [x, y];
  });
  const d = xy.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
  const area = `${d} L${xy[xy.length - 1][0].toFixed(1)},${H - P} L${xy[0][0].toFixed(1)},${H - P} Z`;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Verlauf ${unit || ''}`}
         style={{height}}>
      <line className="axis" x1={P} y1={H - P} x2={W - P} y2={H - P} />
      <path className="area" d={area} style={{fill: color, opacity: 0.12}} />
      <path className="line" d={d} style={{stroke: color}} />
      {xy.filter((_, i) => i % Math.max(1, Math.floor(xy.length / 12)) === 0)
         .map(([x, y], i) => (
           <circle className="dot" key={i} cx={x} cy={y} r="2.5" style={{fill: color}} />
         ))}
    </svg>
  );
}

/* -------------------------------------------------------------- Donut */
function Donut({ segments, size = 120 }) {
  const total = segments.reduce((a, s) => a + (s.value || 0), 0) || 1;
  const r = size / 2 - 10, c = 2 * Math.PI * r;
  let offset = 0;
  return (
    <svg viewBox={`0 0 ${size} ${size}`} style={{width: size, height: size}} role="img"
         aria-label="Verteilung">
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--line)" strokeWidth="12" />
      {segments.map((s, i) => {
        const len = (s.value / total) * c;
        const el = (
          <circle key={i} cx={size / 2} cy={size / 2} r={r} fill="none"
                  stroke={s.color || 'var(--lime)'} strokeWidth="12"
                  strokeDasharray={`${len} ${c - len}`}
                  strokeDashoffset={-offset}
                  transform={`rotate(-90 ${size / 2} ${size / 2})`} />
        );
        offset += len;
        return el;
      })}
    </svg>
  );
}


/* -------------------------------------------------------------- TimeChart */
function fmtTick(ts, span) {
  const d = new Date(ts);
  if (isNaN(d)) return '';
  // Bei Zeiträumen über 3 Tagen Datum, sonst Uhrzeit.
  if (span > 3 * 86400) return d.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit' });
  return d.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
}

function TimeChart({ data, unit, height = 240, color = 'var(--lime)' }) {
  const [hover, setHover] = useState(null);
  const [zoom, setZoom] = useState(null);
  if (!data || data.length < 2) {
    return <div className="empty" style={{ padding: 16 }}>zu wenig Daten für ein Diagramm</div>;
  }
  const W = 760, H = height, PL = 44, PR = 10, PT = 12, PB = 26;
  const iw = W - PL - PR, ih = H - PT - PB;
  const n = data.length;
  const i0 = zoom ? zoom[0] : 0, i1 = zoom ? zoom[1] : n - 1;
  const view = data.slice(i0, i1 + 1);
  const vals = view.map((d) => Number(d.value)).filter((v) => !isNaN(v));
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const span = hi - lo || 1;
  const x = (i) => PL + ((i - i0) / Math.max(1, (i1 - i0))) * iw;
  const y = (v) => PT + ih - ((v - lo) / span) * ih;
  const t0 = new Date(view[0].ts).getTime(), t1 = new Date(view[view.length - 1].ts).getTime();
  const tspan = t1 - t0 || 1;
  const line = view.map((d, k) => `${k ? 'L' : 'M'}${x(i0 + k).toFixed(1)},${y(Number(d.value)).toFixed(1)}`).join(' ');
  const area = `${line} L${x(i1).toFixed(1)},${PT + ih} L${x(i0).toFixed(1)},${PT + ih} Z`;
  const onMove = (ev) => {
    const r = ev.currentTarget.getBoundingClientRect();
    const px = ((ev.clientX - r.left) / r.width) * W;
    const idx = Math.round(i0 + ((px - PL) / iw) * (i1 - i0));
    setHover({ i: Math.max(i0, Math.min(i1, idx)) });
  };
  const doZoom = (factor) => {
    const cur = i1 - i0;
    const next = Math.max(2, Math.min(n - 1, Math.round(cur * factor)));
    const center = hover ? hover.i : Math.round((i0 + i1) / 2);
    let a = Math.max(0, center - Math.round(next / 2));
    let b = Math.min(n - 1, a + next);
    a = Math.max(0, b - next);
    setZoom(next >= n - 1 ? null : [a, b]);
  };
  const hd = hover ? view[hover.i - i0] : null;
  return (
    <div>
      <div className="row" style={{ margin: '0 0 6px', gap: 6 }}>
        <button className="ghost" style={{ padding: '3px 9px', fontSize: 12 }} onClick={() => doZoom(0.5)}>+ Zoom</button>
        <button className="ghost" style={{ padding: '3px 9px', fontSize: 12 }} onClick={() => doZoom(2)}>− Zoom</button>
        {zoom && <button className="ghost" style={{ padding: '3px 9px', fontSize: 12 }} onClick={() => setZoom(null)}>Reset</button>}
        <span className="dim" style={{ fontSize: 12 }}>
          {view.length} Punkte · {shortTime(view[0].ts)} – {shortTime(view[view.length - 1].ts)}
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', height }}
           onMouseMove={onMove} onMouseLeave={() => setHover(null)} role="img" aria-label="Verlauf">
        {[0, 1, 2, 3, 4].map((t) => {
          const v = lo + (span * t) / 4;
          const yy = y(v);
          return (
            <g key={t}>
              <line className="axis" x1={PL} y1={yy} x2={W - PR} y2={yy} />
              <text x={PL - 6} y={yy + 3} textAnchor="end" fontSize="9" fill="var(--dim)">{fmt(v)}</text>
            </g>
          );
        })}
        <path className="area" d={area} style={{ fill: color, opacity: 0.12 }} />
        <path className="line" d={line} style={{ stroke: color }} />
        {[0, 1, 2, 3, 4].map((t) => {
          const idx = Math.round(i0 + ((i1 - i0) * t) / 4);
          return (
            <text key={t} x={x(idx)} y={H - 8} textAnchor="middle" fontSize="9"
                  fill="var(--dim)">{fmtTick(view[idx - i0].ts, tspan)}</text>
          );
        })}
        {hover && (
          <g>
            <line x1={x(hover.i)} y1={PT} x2={x(hover.i)} y2={PT + ih} stroke="var(--dim)" strokeDasharray="3 3" />
            <circle cx={x(hover.i)} cy={y(Number(hd.value))} r="4" style={{ fill: color }} />
          </g>
        )}
      </svg>
      {hd && (
        <div className="ts">{shortTime(hd.ts)} · <b>{fmt(hd.value)} {unit || ''}</b>{hd.count ? ` · ${hd.count} Messungen` : ''}</div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------- Seiten */
function Uebersicht({ summary, devices, loading, seriesMap }) {
  const keys = ORDER.filter((k) => summary[k] !== undefined);
  const rest = Object.keys(summary).filter((k) => !k.endsWith('__ts') && !keys.includes(k));
  const all = [...keys, ...rest];
  if (loading) return <div className="empty">Lade …</div>;
  if (!all.length) {
    return (
      <div className="empty">
        Noch keine Daten.<br />
        Unter „Einrichtung" steht, was fehlt — meist der Cloud-Sync.
      </div>
    );
  }
  const sleepSegs = [
    { label: 'Tief', value: summary.sleep_deep || 0, color: '#7aa2f7' },
    { label: 'REM', value: summary.sleep_rem || 0, color: '#c9a0f5' },
    { label: 'Leicht', value: summary.sleep_light || 0, color: '#c9f464' },
    { label: 'Wach', value: summary.sleep_awake || 0, color: '#ff6b6b' },
  ].filter((x) => x.value > 0);
  const sleepTotal = sleepSegs.reduce((a, s) => a + s.value, 0);

  return (
    <>
      <div className="grid">
        {all.map((k) => {
          const pts = seriesMap[k] || [];
          const vals = pts.map((p) => Number(p.value)).filter((v) => !isNaN(v));
          const delta = vals.length > 1 ? vals[vals.length - 1] - vals[0] : null;
          return (
            <div className="card" key={k}>
              <h2>{LABEL[k] || k}</h2>
              <div className="val">
                {fmt(summary[k])}
                {UNIT[k] ? <span className="unit">{UNIT[k]}</span> : null}
              </div>
              {delta !== null && (
                <div className="ts" style={{color: delta >= 0 ? 'var(--lime)' : 'var(--red)'}}>
                  {delta >= 0 ? '+' : ''}{fmt(delta)} im Verlauf
                </div>
              )}
              <Spark points={pts} unit={UNIT[k]} height={54} />
              <div className="ts">{shortTime(summary[`${k}__ts`])}</div>
            </div>
          );
        })}
      </div>

      {sleepSegs.length > 0 && (
        <>
          <h2 className="sec">Schlafverteilung</h2>
          <div className="panel" style={{display:'flex', gap:20, alignItems:'center', flexWrap:'wrap'}}>
            <Donut segments={sleepSegs} size={130} />
            <div style={{flex:1, minWidth:200}}>
              {sleepSegs.map((s) => (
                <div key={s.label} className="row" style={{margin:'4px 0', gap:8}}>
                  <span style={{width:10, height:10, borderRadius:3, background:s.color, display:'inline-block'}} />
                  <span style={{flex:1}}>{s.label}</span>
                  <b>{fmt(s.value)} min</b>
                  <span className="dim">{Math.round((s.value / (sleepTotal || 1)) * 100)} %</span>
                </div>
              ))}
              <div className="ts" style={{marginTop:6}}>
                Gesamt {fmt(summary.sleep_total != null ? summary.sleep_total : sleepTotal)} min
              </div>
            </div>
          </div>
        </>
      )}

      {devices.length > 0 && (
        <>
          <h2 className="sec">Geräte</h2>
          <table>
            <thead>
              <tr><th>Gerät</th><th>Modell</th><th>Akku</th><th>Zuletzt</th></tr>
            </thead>
            <tbody>
              {devices.map((d) => (
                <tr key={d.device}>
                  <td className="mono">{d.device}</td>
                  <td>{d.model || '–'}</td>
                  <td>{d.battery != null ? `${fmt(d.battery)} %` : '–'}</td>
                  <td>{shortTime(d.last_seen)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

function Verlauf({ metrics, onPick, picked, seriesMap, ranges, agg, setAgg, detail }) {
  return (
    <>
      <div className="row">
        {metrics.map((m) => (
          <button key={m} className={picked === m ? 'act' : 'ghost'} onClick={() => onPick(m)}>
            {LABEL[m] || m}
          </button>
        ))}
      </div>
      {!metrics.length && <div className="empty">Noch keine Metriken vorhanden.</div>}
      {picked && detail && (
        <div className="panel">
          <div className="row" style={{ margin: '0 0 8px' }}>
            <h3 style={{ margin: 0 }}>{LABEL[picked] || picked}</h3>
            <span className="spacer" />
            {['hour', 'day', 'week'].map((a) => (
              <button key={a} className={agg === a ? 'act' : 'ghost'}
                      style={{ padding: '4px 10px', fontSize: 12 }}
                      onClick={() => setAgg(a)}>
                {a === 'hour' ? 'Stunden' : a === 'day' ? 'Tage' : 'Wochen'}
              </button>
            ))}
          </div>
          <TimeChart data={detail} unit={UNIT[picked]} />
        </div>
      )}
      {picked && (
        <div className="panel">
          <h3>{LABEL[picked] || picked} · Rohwerte (letzte 12)</h3>
          <table>
            <thead><tr><th>Zeit</th><th>Wert</th><th>Quelle</th></tr></thead>
            <tbody>
              {(seriesMap[picked] || []).slice(-12).reverse().map((s) => (
                <tr key={s.id}>
                  <td>{shortTime(s.ts)}</td>
                  <td>{fmt(s.value ?? s.text_value)}</td>
                  <td>{s.source}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!!metrics.length && (
        <div className="grid">
          {metrics.map((m) => {
            const pts = seriesMap[m] || [];
            const vals = pts.map((p) => Number(p.value)).filter((v) => !isNaN(v));
            const r = ranges[m] || {};
            return (
              <div className="card" key={m}>
                <h2>{LABEL[m] || m}</h2>
                <div className="val">
                  {vals.length ? fmt(vals[vals.length - 1]) : '–'}
                  {UNIT[m] ? <span className="unit">{UNIT[m]}</span> : null}
                </div>
                <div className="ts">
                  {vals.length} Werte{r.count ? ` · gesamt ${r.count}` : ''}
                  {vals.length ? ` · Ø ${fmt(vals.reduce((a, b) => a + b, 0) / vals.length)}` : ''}
                </div>
                <Spark points={pts} unit={UNIT[m]} height={64} />
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}

function Quellen({ status, onSync, onBle, busy, msg, mqtt, onMqtt, mqttMsg,
                    onLogin, onCode, onLogout, onResend }) {
  const [userId, setUserId] = useState((status.cloud_login && status.cloud_login.username) || '');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const login = status.cloud_login || {};
  const [host, setHost] = useState((mqtt && mqtt.host) || '');
  const [port, setPort] = useState((mqtt && mqtt.port) || 1883);
  const [prefix, setPrefix] = useState((mqtt && mqtt.prefix) || 'miband');
  useEffect(() => { if (mqtt && mqtt.host) setHost(mqtt.host); }, [mqtt && mqtt.host]);
  return (
    <>
      <div className="panel">
        <h3>Weg 1 · Bluetooth direkt (kein Cloud-Kontakt)</h3>
        <p>
          Braucht einen USB-Bluetooth-Adapter am Proxmox-Host, der an den LXC durchgereicht ist,
          plus ein Backend, das das Band-Protokoll spricht (<code>band8</code> bzw. <code>mibandctl</code>).
          Einmal-Paarung mit <code>encrypt_key</code> aus <code>huami-token</code>.
        </p>
        <p>
          Status: <span className={`badge ${status.ble_ready ? 'on' : 'off'}`}>
            {status.ble_ready ? 'bereit' : 'nicht bereit'}
          </span>{' '}
          <span className="mono">{status.ble_tool || 'kein Backend'}</span>
          {status.ble_last ? ` · letzter Poll ${shortTime(status.ble_last)}` : ''}
        </p>
        <div className="row">
          <button className="act" onClick={onBle} disabled={busy}>{busy ? '…' : 'BLE-Poll starten'}</button>
        </div>
      </div>

      <div className="panel">
        <h3>Weg 2 · Mi-Fitness-Cloud (Standard-App auf dem iPhone)</h3>
        <p>
          Die App lädt die Daten in die Mi-Cloud; die Bridge holt sie von dort ab.
          Es wird nichts hochgeladen — nur gelesen.
        </p>
        <p>
          Status:{' '}
          <span className={`badge ${status.cloud_ready ? 'on' : 'off'}`}>
            {status.cloud_ready ? 'Konto verbunden' : 'nicht verbunden'}
          </span>{' '}
          <span className="mono">{status.cloud_region || 'de'}</span>
          {status.cloud_last ? ` · letzter Sync ${shortTime(status.cloud_last)}` : ''}
        </p>

        {login.stage === 'error' && login.message && (
          <div className="msg err" style={{whiteSpace:'pre-wrap', marginBottom:10}}>
            <b>Anmeldung fehlgeschlagen:</b> {login.message}
            <br />
            <span style={{fontSize:12}}>
              Meist ist der Code abgelaufen (10 Minuten) oder er wurde schon benutzt.
              Nochmal „Anmelden" klicken → neuen Code anfordern.
            </span>
          </div>
        )}

        {login && login.needs_code ? (
          <div style={{borderTop: '1px solid var(--line)', paddingTop: 10, marginTop: 10}}>
            <p><b>Code aus der E-Mail eingeben</b> ({login.username})</p>
            <label>2FA-Code</label>
            <input value={code} onChange={(e) => setCode(e.target.value)}
                   placeholder="123456" inputMode="numeric" />
            <div className="row" style={{marginTop: 10}}>
              <button className="act" disabled={busy} onClick={() => onCode(code)}>
                Code bestätigen
              </button>
              <button className="ghost" disabled={busy} onClick={() => onResend()}>
                Code erneut senden
              </button>
              <button className="ghost" disabled={busy} onClick={() => onLogout()}>
                Abbrechen
              </button>
            </div>
          </div>
        ) : (
          <div style={{borderTop: '1px solid var(--line)', paddingTop: 10, marginTop: 10}}>
            <p><b>Anmelden mit Xiaomi-Konto</b> (2FA-Code kommt per E-Mail)</p>
            <label>E-Mail oder Telefon</label>
            <input value={userId} onChange={(e) => setUserId(e.target.value)}
                   placeholder="name@example.com" autoComplete="username" />
            <label>Passwort</label>
            <input value={password} onChange={(e) => setPassword(e.target.value)}
                   type="password" autoComplete="current-password" />
            <div className="row" style={{marginTop: 12}}>
              <button className="act" disabled={busy}
                      onClick={() => onLogin(userId, password)}>
                Anmelden
              </button>
              {status.cloud_ready && (
                <button className="ghost" disabled={busy} onClick={() => onLogout()}>
                  Abmelden
                </button>
              )}
            </div>
            <p style={{fontSize: 12}}>
              Alternativ ohne Konto-Login: <code>user_id</code> + <code>passToken</code>{' '}
              direkt eintragen — Anleitung in docs/TOKEN.md.
            </p>
          </div>
        )}

        <div className="row" style={{marginTop: 10}}>
          <button className="ghost" disabled={busy} onClick={onSync}>
            {busy ? '…' : 'Cloud-Sync starten'}
          </button>
        </div>
      </div>

      <div className="panel">
        <h3>Weg 3 · MQTT → Home Assistant</h3>
        <p>
          Die Bridge sendet alle Tagessummen als MQTT-Topics
          (<code>{prefix}/&lt;metrik&gt;/state</code>) plus Home-Assistant-Discovery.
          HA legt die Sensoren dann automatisch an.
        </p>
        <p>
          Status:{' '}
          <span className={`badge ${mqtt && mqtt.active ? 'on' : 'off'}`}>
            {mqtt && mqtt.active ? 'Publisher läuft' : 'Publisher aus'}
          </span>{' '}
          <span className="mono">{mqtt && mqtt.host ? `${mqtt.host}:${mqtt.port}` : 'kein Broker'}</span>
          {mqtt && mqtt.last_publish ? ` · letztes Publish ${shortTime(mqtt.last_publish)}` : ''}
        </p>
        <label>Broker-Host</label>
        <input value={host} onChange={(e) => setHost(e.target.value)} placeholder="192.168.178.10" />
        <label>Port</label>
        <input value={port} onChange={(e) => setPort(e.target.value)} inputMode="numeric" />
        <label>Topic-Prefix</label>
        <input value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="miband" />
        <div className="row" style={{ marginTop: 12 }}>
          <button className="act" disabled={busy}
            onClick={() => onMqtt('start', { host, port: Number(port) || 1883, prefix })}>
            Publisher starten
          </button>
          <button className="ghost" disabled={busy}
            onClick={() => onMqtt('publish', { host, port: Number(port) || 1883, prefix })}>
            Jetzt senden
          </button>
          <button className="ghost" disabled={busy} onClick={() => onMqtt('stop', {})}>
            Stoppen
          </button>
        </div>
        {mqttMsg && <div className={`msg ${mqttMsg.kind}`}>{mqttMsg.text}</div>}
      </div>

      {msg && <div className={`msg ${msg.kind}`}>{msg.text}</div>}
    </>
  );
}

function Einstellungen({ status }) {
  return (
    <>
      <div className="panel">
        <h3>Laufzeit</h3>
        <p>Modus: <b className="mono">{status.mode}</b></p>
        <p>BLE-Intervall: <b className="mono">{status.ble_interval}s</b></p>
        <p>Letzter Cloud-Sync: <b>{status.cloud_last ? shortTime(status.cloud_last) : '–'}</b></p>
        <p>Letzter BLE-Poll: <b>{status.ble_last ? shortTime(status.ble_last) : '–'}</b></p>
      </div>
      <div className="panel">
        <h3>Wartung</h3>
        <p>
          Update: <code>bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/MiBandBridge/main/install/mibandbridge.sh)"</code>
        </p>
        <p>Deinstall: <code>bash /root/mibandbridge-uninstall.sh</code> (oder CT löschen)</p>
        <p>Logs: <code>journalctl -u mibandbridge -n 100</code></p>
      </div>
      <div className="panel">
        <h3>MQTT</h3>
        <p>Host: <b className="mono">{(status.mqtt && status.mqtt.host) || '–'}</b>{' '}
          {status.mqtt && status.mqtt.host ? `:${status.mqtt.port}` : ''}</p>
        <p>Prefix: <b className="mono">{status.mqtt ? status.mqtt.prefix : '–'}</b></p>
        <p>Publish-Intervall: <b>{status.mqtt ? status.mqtt.interval : '–'} s</b></p>
        <p>Letztes Publish: <b>{status.mqtt && status.mqtt.last_publish ? shortTime(status.mqtt.last_publish) : '–'}</b></p>
      </div>
      <div className="panel">
        <h3>Letzte Ereignisse</h3>
        <table>
          <thead><tr><th>Zeit</th><th>Quelle</th><th>Ereignis</th></tr></thead>
          <tbody>
            {(status.log || []).slice(0, 15).map((l) => (
              <tr key={l.id}><td>{shortTime(l.ts)}</td><td>{l.source}</td><td>{l.info}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}


function Einrichtung({ status, summary, devices, onGoto }) {
  const metrics = Object.keys(summary).filter((k) => !k.endsWith('__ts'));
  const mqtt = status.mqtt || {};
  const steps = [
    {
      id: 1,
      title: 'Mi-Fitness-Konto verbinden',
      done: !!status.cloud_ready,
      body: status.cloud_ready
        ? `Verbunden (Region ${status.cloud_region || 'de'}).`
        : 'Quellen → Weg 2 → E-Mail + Passwort → Anmelden → Code aus der Mail.',
      action: !status.cloud_ready && { label: 'Zu Quellen', tab: 'quellen' },
    },
    {
      id: 2,
      title: 'Daten aus der Cloud holen',
      done: metrics.length > 0,
      body: metrics.length > 0
        ? `${metrics.length} Metriken gespeichert, letzter Sync ${shortTime(status.cloud_last)}.`
        : 'Nach dem Login läuft der Sync automatisch alle 15 Minuten — oder „Cloud-Sync starten".',
      action: metrics.length === 0 && { label: 'Zu Quellen', tab: 'quellen' },
    },
    {
      id: 3,
      title: 'MQTT-Broker eintragen',
      done: !!mqtt.host,
      body: mqtt.host
        ? `${mqtt.host}:${mqtt.port}, Prefix „${mqtt.prefix}"`
        : 'Quellen → Weg 3 → Broker-Host (z. B. die HA-IP) + Port 1883 → Publisher starten.',
      action: !mqtt.host && { label: 'Zu Quellen', tab: 'quellen' },
    },
    {
      id: 4,
      title: 'Publisher läuft',
      done: !!mqtt.active,
      body: mqtt.active
        ? `Aktiv, letztes Publish ${shortTime(mqtt.last_publish) || '–'}.`
        : 'Startet automatisch, sobald der Broker eingetragen ist. Trägt sich der Dienst nicht, siehe Logs.',
    },
    {
      id: 5,
      title: 'In Home Assistant prüfen',
      done: false,
      body: 'HA → Einstellungen → Geräte & Dienste → MQTT. Dort erscheint das Gerät „Mi Band" mit den Sensoren.',
      action: { label: 'Sensor-Liste', tab: 'sensorliste' },
    },
  ];
  const doneCount = steps.filter((s) => s.done).length;
  return (
    <>
      <div className="panel">
        <h3>Einrichtung · {doneCount} von {steps.length} Schritten</h3>
        <p>
          Diese Liste zeigt live, was noch fehlt. Klick auf den Knopf springt
          direkt zum passenden Feld.
        </p>
      </div>
      {steps.map((st) => (
        <div className="panel" key={st.id} style={{opacity: st.done ? 0.75 : 1}}>
          <h3>
            <span className={`badge ${st.done ? 'on' : 'off'}`}>
              {st.done ? '✓' : st.id}
            </span>{' '}
            {st.title}
          </h3>
          <p>{st.body}</p>
          {st.action && (
            <button className="ghost" onClick={() => onGoto(st.action.tab)}>
              {st.action.label}
            </button>
          )}
        </div>
      ))}
    </>
  );
}

function Sensorliste({ status }) {
  const ents = [
    ['sensor.miband_steps', 'Schritte (total_increasing)'],
    ['sensor.miband_distance', 'Distanz in m'],
    ['sensor.miband_calories', 'Kalorien'],
    ['sensor.miband_heart_rate', 'Herzfrequenz (letzte Messung)'],
    ['sensor.miband_resting_heart_rate', 'Ruhepuls'],
    ['sensor.miband_spo2', 'SpO₂'],
    ['sensor.miband_stress', 'Stress'],
    ['sensor.miband_sleep_total', 'Schlaf gesamt (min)'],
    ['sensor.miband_sleep_deep', 'Tiefschlaf (min)'],
    ['sensor.miband_sleep_light', 'Leichtschlaf (min)'],
    ['sensor.miband_sleep_rem', 'REM (min)'],
    ['sensor.miband_sleep_awake', 'Wach (min)'],
    ['sensor.miband_battery', 'Akku %'],
    ['sensor.miband_weight', 'Gewicht'],
  ];
  const prefix = (status.mqtt && status.mqtt.prefix) || 'miband';
  return (
    <>
      <div className="panel">
        <h3>So siehst du die Sensoren in Home Assistant</h3>
        <p>
          HA legt sie per Discovery automatisch an. Prüfen:
          <br />
          <b>Einstellungen → Geräte &amp; Dienste → MQTT</b> → Gerät „Mi Band".
          <br />
          Oder: <b>Entwicklerwerkzeuge → Zustände</b> → Filter <code>{prefix}</code>.
        </p>
        <p style={{fontSize:12}}>
          Fehlt die MQTT-Integration? Einstellungen → Geräte &amp; Dienste →
          Integration hinzufügen → MQTT → Broker eintragen.
        </p>
      </div>
      <table>
        <thead><tr><th>Entity-ID</th><th>Bedeutung</th></tr></thead>
        <tbody>
          {ents.map(([e, d]) => (
            <tr key={e}><td className="mono">{e}</td><td>{d}</td></tr>
          ))}
        </tbody>
      </table>
      <div className="panel" style={{marginTop:14}}>
        <h3>Wenn nichts ankommt</h3>
        <p>Topics am Broker prüfen: <code>mosquitto_sub -h &lt;broker&gt; -t '{prefix}/#' -v</code></p>
        <p>Publisher-Log: <code>journalctl -u mibandbridge-mqtt -n 50</code></p>
        <p>Broker im LXC erreichbar? <code>nc -zv &lt;broker&gt; 1883</code></p>
      </div>
    </>
  );
}

/* --------------------------------------------------------------------- App */
export default function App() {
  const [tab, setTab] = useState('uebersicht');
  const [summary, setSummary] = useState({});
  const [devices, setDevices] = useState([]);
  const [metrics, setMetrics] = useState([]);
  const [status, setStatus] = useState({});
  const [seriesMap, setSeriesMap] = useState({});
  const [ranges, setRanges] = useState({});
  const [agg, setAgg] = useState('hour');
  const [detail, setDetail] = useState([]);
  const [picked, setPicked] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const [mqttMsg, setMqttMsg] = useState(null);

  const flash = useCallback((text, kind = 'ok') => {
    setMsg({ text, kind });
    setTimeout(() => setMsg(null), 6000);
  }, []);

  const load = useCallback(async () => {
    try {
      const [s, d, m, st, rg] = await Promise.all([
        api('/api/summary'), api('/api/devices'), api('/api/metrics'),
        api('/api/status'), api('/api/range'),
      ]);
      setRanges(rg || {});
      setSummary(s.values || {});
      setDevices(d);
      setMetrics(m);
      setStatus(st);
      if (m.length) setPicked((cur) => cur || (m.includes('steps') ? 'steps' : m[0]));
    } catch (e) {
      flash(`Laden fehlgeschlagen: ${e.message}`, 'err');
    } finally {
      setLoading(false);
    }
  }, [flash]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    let cancel = false;
    const want = metrics;
    if (!want.length) return;
    Promise.all(want.map((m) =>
      api(`/api/series?metric=${encodeURIComponent(m)}&limit=60`)
        .then((rows) => [m, rows])
        .catch(() => [m, []])))
      .then((pairs) => {
        if (cancel) return;
        const next = {};
        for (const [m, rows] of pairs) next[m] = rows;
        setSeriesMap(next);
      });
    return () => { cancel = true; };
  }, [metrics, flash]);

  useEffect(() => {
    if (!picked) { setDetail([]); return; }
    let cancel = false;
    api(`/api/series?metric=${encodeURIComponent(picked)}&agg=${agg}&limit=400`)
      .then((rows) => {
        if (cancel) return;
        if (rows.length > 1) { setDetail(rows); return; }
        // 1 Punkt = kein Chart -> feinkörniger aggregieren
        const finer = agg === 'week' ? 'day' : 'hour';
        return api(`/api/series?metric=${encodeURIComponent(picked)}&agg=${finer}&limit=400`)
          .then((r2) => { if (!cancel) setDetail(r2); });
      })
      .catch(() => { if (!cancel) setDetail([]); });
    return () => { cancel = true; };
  }, [picked, agg, ranges]);

  const act = async (path, body, label) => {
    setBusy(true);
    try {
      const r = await api(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
      });
      flash(`${label}: ${r.ingested ?? 0} Messwerte`);
      await load();
    } catch (e) {
      flash(`${label} fehlgeschlagen: ${e.message}`, 'err');
    } finally {
      setBusy(false);
    }
  };

  const mqttAct = async (action, body) => {
    setBusy(true);
    setMqttMsg(null);
    try {
      const r = await api('/api/mqtt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, ...body }),
      });
      const txt = action === 'publish' ? `${r.published} Topics gesendet`
        : action === 'stop' ? 'Publisher gestoppt' : 'Publisher gestartet';
      setMqttMsg({ text: txt, kind: 'ok' });
      await load();
    } catch (e) {
      setMqttMsg({ text: `MQTT fehlgeschlagen: ${e.message}`, kind: 'err' });
    } finally {
      setBusy(false);
    }
  };

  const cloudLogin = async (username, password) => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await api('/api/cloud/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      const st = r.login || {};
      flash(st.needs_code ? '2FA-Code per E-Mail verschickt' : 'Angemeldet');
      await load();
    } catch (e) {
      flash(`Anmeldung fehlgeschlagen: ${e.message}`, 'err');
    } finally {
      setBusy(false);
    }
  };

  const cloudCode = async (code) => {
    setBusy(true);
    try {
      await api('/api/cloud/code', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code }),
      });
      flash('Angemeldet');
      await load();
      act('/api/sync/cloud', {}, 'Cloud-Sync');
    } catch (e) {
      flash(`Code abgelehnt: ${e.message}`, 'err');
    } finally {
      setBusy(false);
    }
  };

  const cloudResend = async () => {
    setBusy(true);
    try {
      await api('/api/cloud/resend', { method: 'POST' });
      flash('Neuer Code per E-Mail verschickt');
      await load();
    } catch (e) {
      flash(`Code-Versand fehlgeschlagen: ${e.message}`, 'err');
    } finally {
      setBusy(false);
    }
  };

  const cloudLogout = async () => {
    setBusy(true);
    try {
      await api('/api/cloud/logout', { method: 'POST' });
      flash('Abgemeldet');
      await load();
    } catch (e) {
      flash(`Abmelden fehlgeschlagen: ${e.message}`, 'err');
    } finally {
      setBusy(false);
    }
  };

  const saveSecrets = async (data) => {
    setBusy(true);
    try {
      await api('/api/secrets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
      flash('Credentials gespeichert');
      await load();
    } catch (e) {
      flash(`Speichern fehlgeschlagen: ${e.message}`, 'err');
    } finally {
      setBusy(false);
    }
  };

  const tabs = [
    ['uebersicht', 'Übersicht'], ['verlauf', 'Verlauf'],
    ['quellen', 'Quellen'], ['einrichtung', 'Einrichtung'],
    ['sensorliste', 'Sensoren'], ['einstellungen', 'Einstellungen'],
  ];
  const modeLabel = status.mode === 'ble' ? 'BLE' : status.mode === 'cloud' ? 'Cloud' : status.mode || '–';

  return (
    <>
      <header>
        <h1>Mi<span>Band</span>Bridge</h1>
        <span className={`badge ${status.ble_ready ? 'on' : 'off'}`}>BLE {status.ble_ready ? 'ok' : 'aus'}</span>
        <span className={`badge ${status.cloud_ready ? 'on' : 'off'}`}>Cloud {status.cloud_ready ? 'ok' : 'offen'}</span>
        <span className="spacer" />
        <span className="badge">Modus {modeLabel}</span>
        <nav>
          {tabs.map(([id, label]) => (
            <button key={id} className={tab === id ? 'active' : ''} onClick={() => setTab(id)}>
              {label}
            </button>
          ))}
        </nav>
      </header>
      <main>
        {tab === 'uebersicht' && (
          <Uebersicht summary={summary} devices={devices} loading={loading}
                      seriesMap={seriesMap} />
        )}
        {tab === 'verlauf' && (
          <Verlauf metrics={metrics} picked={picked} onPick={setPicked}
                   seriesMap={seriesMap} ranges={ranges} agg={agg} setAgg={setAgg}
                   detail={detail} />
        )}
        {tab === 'quellen' && (
          <Quellen status={status} busy={busy} msg={msg}
            onSync={() => act('/api/sync/cloud', {}, 'Cloud-Sync')}
            onBle={() => act('/api/sync/ble', {}, 'BLE-Poll')}
            mqtt={status.mqtt} onMqtt={mqttAct} mqttMsg={mqttMsg}
            onLogin={cloudLogin} onCode={cloudCode} onLogout={cloudLogout}
            onResend={cloudResend} />
        )}
        {tab === 'einrichtung' && (
          <Einrichtung status={status} summary={summary} devices={devices}
                       onGoto={setTab} />
        )}
        {tab === 'sensorliste' && <Sensorliste status={status} />}
        {tab === 'einstellungen' && <Einstellungen status={status} />}
      </main>
    </>
  );
}