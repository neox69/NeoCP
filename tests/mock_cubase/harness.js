// Minimal simulation of Cubase's MIDI Remote API, used to run the real bridge
// script under Node for end-to-end tests. stdin/stdout carry MIDI as text lines:
//   "sx <hex bytes>"  sysex      "cc <ch> <cc> <val>"   control change
'use strict'
const vm = require('vm'), fs = require('fs'), readline = require('readline')
const scriptPath = process.argv[2]
const log = (...a) => process.stderr.write(a.join(' ') + '\n')

const names = ['Drums', 'Bass', 'Keys']
const executed = []
const daWrites = []           // commands executed
const actionsTriggered = []
let tempo = 120
const valueBindings = []      // {cv, hv}
const nrpnMap = {}            // "ch:nrpn" -> cv
const hostValues = new Map()  // hv -> value

function makeCV(name) {
  const cv = { name, value: 0, mMidiBinding: null }
  cv.mMidiBinding = {
    setInputPort() { return cv.mMidiBinding }, setOutputPort() { return cv.mMidiBinding },
    bindToControlChange14BitNRPN(ch, n) { nrpnMap[ch + ':' + n] = cv; return {} },
  }
  cv.setProcessValue = (dev, v) => { cv.value = v; onSurfaceChange(cv, v) }
  cv.getProcessValue = () => cv.value
  return cv
}
function onSurfaceChange(cv, v) {
  for (const b of valueBindings) if (b.cv === cv) setHost(b.hv, v)
  if (cv.command && v > 0) executed.push(cv.command)
}
function setHost(hv, v) {
  hostValues.set(hv, v)
  const m = /\.ch(\d+)\.mValue\.mSelected$/.exec(String(hv.__path))
  if (m && v > 0.5) { const sel = page.mHostAccess.mTrackSelection.mMixerChannel; sel.mOnTitleChange && sel.mOnTitleChange(dev, mapping, names[+m[1] - 1] || 'ch') }
  for (const b of valueBindings) if (b.hv === hv) {
    if (b.cv.mOnProcessValueChange) b.cv.mOnProcessValueChange(dev, v)
    if (b.cv.mOnDisplayValueChange) b.cv.mOnDisplayValueChange(dev, (v * 100).toFixed(1), 'u')
  }
}

// generic host object: any property is a child host object, any call returns itself (chainable)
function hostObj(path) {
  const cache = {}, assigned = {}
  const target = function () {}
  const p = new Proxy(target, {
    get(t, k) {
      if (k in assigned) return assigned[k]
      if (k === 'getByIndex') return i => cache['#' + i] || (cache['#' + i] = hostObj(path + '[' + i + ']'))
      if (k === 'makeMixerBankChannel') { let n = 0; return () => { const c = hostObj(path + '.ch' + (cache.__n = (cache.__n || 0) + 1)); (p.__channels = p.__channels || []).push(c); return c } }
      if (k === 'makeInsertEffectViewer' || k === 'makeMixerBankZone') return name => cache['@' + name] || (cache['@' + name] = hostObj(path + '.' + name))
      if (k === '__path') return path
      if (k === 'accessSlotAtIndex' || /^(include|exclude|setFollow|setWrap)/.test(String(k))) return () => p
      if (k === 'makeParameterValue') return () => hostObj(path + '.param' + (cache.__pn = (cache.__pn || 0) + 1))
      if (k === 'trigger') return () => actionsTriggered.push(path)
      if (k === 'setTempoBPM') return (m, bpm) => { tempo = bpm; const f = assigned_td().mOnChangeTempoBPM; f && f(dev, m, bpm) }
      if (k === 'setTime') return (m, s) => { const f = p.mOnChange; f && f(dev, m, s, 'Bars+Beats') }
      if (k === 'getRuntimeID') return () => 7
      if (k === 'getUniqueIDString') return () => 'uid-' + path
      if (k === 'increment' || k === 'decrement') return () => {}
      if (k === 'makeDirectAccess') return () => makeDA()
      if (k === '__channels') return assigned.__channels
      if (typeof k === 'symbol') return undefined
      return cache[k] || (cache[k] = hostObj(path + '.' + String(k)))
    },
    set(t, k, v) { assigned[k] = v; return true },
    has(t, k) { return true },
    apply() { return p },
  })
  return p
}
let tdRef = null
function assigned_td() { return tdRef }

function makeDA() {
  const params = {
    10: { t: 'Threshold', v: 0.5 }, 11: { t: 'Ratio', v: 0.25 },
    // insert-chain fixtures (Pro-Q style EQ band + a gain plug-in that clamps like Blue Cat Gain does)
    10004202: { t: 'Bypass', v: 0, disp: v => (v > 0.5 ? 'On' : 'Off'), u: '' },
    4203: { t: 'Band 1 Frequency', v: 0.5, disp: v => (10 * Math.pow(10, 3.477 * v)).toFixed(0), u: 'Hz', parse: s => Math.log10(parseFloat(s) / 10) / 3.477 },
    4204: { t: 'Band 1 Gain', v: 0.5, disp: v => ((v - 0.5) * 60).toFixed(1), u: 'dB', parse: s => parseFloat(s) / 60 + 0.5 },
    4300: { t: 'Gain', v: 0.5, min: 0.1, disp: v => ((v - 0.5) * 120).toFixed(1), u: 'dB', parse: s => parseFloat(s) / 120 + 0.5 },
    // Cubase 16 slot parameters (Spanish UI): activate, effect type (its display is the plug-in name)
    4098: { t: 'Activ.', v: 0, disp: v => (v > 0.5 ? 'Activ.' : 'Desact.'), u: '' },
    4125: { t: 'Tipo de efecto', v: 0, u: '' },
    // channel fader (simplified scale: 0.75 = 0 dB, 48 dB per unit) and read-automation switch
    1025: { t: 'Volumen', v: 0.75, disp: v => ((v - 0.75) * 48).toFixed(2), u: 'dB', parse: s => parseFloat(s) / 48 + 0.75 },
    4014: { t: 'Leer automatización', v: 0, disp: v => (v > 0.5 ? 'Activ.' : 'Desact.'), u: '' },
    4400: { t: 'Threshold', v: 0.7, disp: v => (-60 + 60 * v).toFixed(1), u: 'dB', parse: s => (parseFloat(s) + 60) / 60 },
  }
  const nodes = {
    1: { t: 'Kick', type: 'MixerChannel', kids: [2, 3, 4, 5, 9, 20] },
    2: { t: 'Compressor', type: 'InsertSlot', kids: [], params: [10, 11], slot: 'fx' },
    3: { t: 'EQ', type: 'ChannelEQ', kids: [] },
    4: { t: '', type: 'InstrumentSlot', kids: [], slot: 'inst' },
    5: { t: 'Inserts', type: 'InsertContainer', kids: [6, 7, 8] },
    6: { t: 'FabFilter Pro-Q 3', type: 'Plugin', kids: [], params: [10004202, 4203, 4204] },
    7: { t: 'Blue Cat Gain', type: 'Plugin', kids: [], params: [10004202, 4300] },
    8: { t: '', type: 'Plugin', kids: [], params: [] },
    9: { t: 'Vocal', type: 'AudioChannel', kids: [5], params: [1025, 4014] },
    // Cubase 16 layout: container -> Slot objects ('1', '2') -> the plug-in object as the slot's child
    20: { t: 'Bus 16', type: 'AudioChannel', kids: [21] },
    21: { t: 'Inserciones', type: 'Inserts', kids: [22, 24] },
    22: { t: '1', type: 'Slot', kids: [23], params: [4098, 4125], fx: 'FabFilter Pro-C 2 (Mono)' },
    23: { t: 'FabFilter Pro-C 2 (Mono)', type: '', kids: [], params: [4400] },
    24: { t: '2', type: 'Slot', kids: [], params: [4098, 4125], fx: 'Ningún efecto' },
  }
  const fx = [{ mPluginName: 'REVerence', mPluginUID: 'ABC123', mPluginVendor: 'Steinberg', mSubCategories: 'Fx|Reverb' }, { mPluginName: 'Compressor', mPluginUID: 'CMP1', mPluginVendor: 'Steinberg', mSubCategories: 'Fx|Dynamics' }]
  const inst = [{ mPluginName: 'HALion Sonic', mPluginUID: 'HS7', mPluginVendor: 'Steinberg', mSubCategories: 'Instrument|Synth|Sampler' }, { mPluginName: 'Retrologue', mPluginUID: 'RETRO2', mPluginVendor: 'Steinberg', mSubCategories: 'Instrument|Synth' }]
  return {
    activate() {}, deactivate() {},
    getBaseObjectID: () => 1,
    getNumberOfChildObjects: (m, id) => nodes[id].kids.length,
    getChildObjectID: (m, id, i) => nodes[id].kids[i],
    getObjectTitle: (m, id) => nodes[id].t, getObjectTypeName: (m, id) => nodes[id].type,
    getObjectUniqueName: (m, id) => 'n' + id, getObjectUniqueIDString: (m, id) => 'u' + id,
    getNumberOfParameters: (m, id) => (nodes[id].params || []).length,
    getParameterTagByIndex: (m, id, i) => nodes[id].params[i],
    getParameterTitle: (m, id, tag) => params[tag].t,
    getParameterProcessValue: (m, id, tag) => params[tag].v,
    setParameterProcessValue: (m, id, tag, v) => { const q = params[tag]; q.v = Math.max(q.min || 0, v); daWrites.push([id, tag, v]) },
    setParameterDisplayValue: (m, id, tag, s) => { const q = params[tag]; q.v = q.parse ? Math.max(q.min || 0, q.parse(s)) : parseFloat(s) / 100 },
    getParameterDisplayValue: (m, id, tag) => (tag === 4125 ? nodes[id].fx : params[tag].disp ? params[tag].disp(params[tag].v) : (params[tag].v * 100).toFixed(1)),
    getParameterDisplayUnits: (m, id, tag) => (params[tag].u !== undefined ? params[tag].u : 'dB'), getParameterDefaultProcessValue: () => 0.5,
    mPluginManager: {
      getNumberOfPluginCollections: (m, id) => (nodes[id] && nodes[id].slot ? 1 : 0), getIndexOfDefaultPluginCollection: () => 0, getIndexOfActivePluginCollection: () => 0,
      getPluginCollectionByIndex: (m, id) => ({ mName: 'All', mEntries: nodes[id].slot === 'inst' ? inst : fx }),
      trySetSlotPlugin: (m, id, uid) => { executed.push('load:' + id + ':' + uid); nodes[id].t = uid; return true }, resetSlotPlugin: () => {},
    },
  }
}

let midiIn, midiOut, page, driver
const dev = {}, mapping = {}
const api = {
  mDefaults: { getAppName: () => 'MockCubase', mAppVersion: { getVersionString: () => '15.0.20' },
    getNumberOfInsertEffectSlots: () => 16, getNumberOfSendSlots: () => 8, getNumberOfQuickControls: () => 8, getMaxGainFactor: () => 4 },
  makeDeviceDriver() {
    const det = { expectInputNameContains() { return det }, expectOutputNameContains() { return det } }
    driver = {
      mPorts: { makeMidiInput: () => (midiIn = {}), makeMidiOutput: () => (midiOut = { sendMidi: (d, bytes) => out('sx ' + Buffer.from(bytes).toString('hex')) }) },
      makeDetectionUnit: () => ({ detectPortPair: () => det }),
      mSurface: { makeCustomValueVariable: makeCV, makeLabelField: () => ({}) },
      mMapping: { makePage: () => (page = {
        mHostAccess: (() => { const h = hostObj('host'); tdRef = h.mTransport.mTimeDisplay; return h })(),
        makeValueBinding(cv, hv) { valueBindings.push({ cv, hv }); return { setValueTakeOverModeJump() {} } },
        makeCommandBinding(cv, cat, cmd) { cv.command = cat + '/' + cmd; return { canPerform: () => true } },
        makeActionBinding() { return {} },
      }) },
    }
    return driver
  },
}
function out(line) { process.stdout.write(line + '\n') }

const src = fs.readFileSync(scriptPath, 'utf8')
vm.runInNewContext(src, { require: () => api, console: { log: (...a) => log(...a) } }, { filename: scriptPath })

// activation + initial host state
page.mOnActivate(dev, mapping)
const host = page.mHostAccess
const bankZone = host.mMixConsole.makeMixerBankZone('MCP Bank')
;(bankZone.__channels || []).forEach((c, i) => { if (i < names.length && c.mOnTitleChange) c.mOnTitleChange(dev, mapping, names[i]) })
const ioZone = host.mMixConsole.makeMixerBankZone('MCP IO')
;(ioZone.__channels || []).forEach((c, i) => { if (i === 0 && c.mOnTitleChange) c.mOnTitleChange(dev, mapping, 'Stereo Out') })
const sel = host.mTrackSelection.mMixerChannel
sel.mOnTitleChange && sel.mOnTitleChange(dev, mapping, 'Drums')
tdRef.mOnChangeTempoBPM && tdRef.mOnChangeTempoBPM(dev, mapping, 120)
setInterval(() => page.mOnIdle(dev, mapping), 5)

const nrpnState = {}
const rl = readline.createInterface({ input: process.stdin })
rl.on('close', () => setTimeout(() => process.exit(0), 100))
rl.on('line', line => {
  const parts = line.trim().split(' ')
  if (parts[0] === 'sx') midiIn.mOnSysex(dev, Array.from(Buffer.from(parts[1], 'hex')))
  else if (parts[0] === 'cc') {
    const ch = +parts[1], cc = +parts[2], v = +parts[3]
    const st = nrpnState[ch] || (nrpnState[ch] = {})
    if (cc === 99) st.msb = v; else if (cc === 98) st.lsb = v; else if (cc === 6) st.dmsb = v
    else if (cc === 38) {
      const cv = nrpnMap[ch + ':' + ((st.msb << 7) | st.lsb)]
      if (cv) cv.setProcessValue(dev, ((st.dmsb << 7) | v) / 16383)
    }
  } else if (parts[0] === 'q') {
    out('info ' + JSON.stringify({ executed, actionsTriggered, tempo, daWrites: daWrites.length }))
  }
})
