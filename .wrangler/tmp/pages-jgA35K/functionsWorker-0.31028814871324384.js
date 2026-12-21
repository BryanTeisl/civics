var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/_internal/utils.mjs
// @__NO_SIDE_EFFECTS__
function createNotImplementedError(name) {
  return new Error(`[unenv] ${name} is not implemented yet!`);
}
__name(createNotImplementedError, "createNotImplementedError");
// @__NO_SIDE_EFFECTS__
function notImplemented(name) {
  const fn = /* @__PURE__ */ __name(() => {
    throw /* @__PURE__ */ createNotImplementedError(name);
  }, "fn");
  return Object.assign(fn, { __unenv__: true });
}
__name(notImplemented, "notImplemented");
// @__NO_SIDE_EFFECTS__
function notImplementedClass(name) {
  return class {
    __unenv__ = true;
    constructor() {
      throw new Error(`[unenv] ${name} is not implemented yet!`);
    }
  };
}
__name(notImplementedClass, "notImplementedClass");

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/internal/perf_hooks/performance.mjs
var _timeOrigin = globalThis.performance?.timeOrigin ?? Date.now();
var _performanceNow = globalThis.performance?.now ? globalThis.performance.now.bind(globalThis.performance) : () => Date.now() - _timeOrigin;
var nodeTiming = {
  name: "node",
  entryType: "node",
  startTime: 0,
  duration: 0,
  nodeStart: 0,
  v8Start: 0,
  bootstrapComplete: 0,
  environment: 0,
  loopStart: 0,
  loopExit: 0,
  idleTime: 0,
  uvMetricsInfo: {
    loopCount: 0,
    events: 0,
    eventsWaiting: 0
  },
  detail: void 0,
  toJSON() {
    return this;
  }
};
var PerformanceEntry = class {
  static {
    __name(this, "PerformanceEntry");
  }
  __unenv__ = true;
  detail;
  entryType = "event";
  name;
  startTime;
  constructor(name, options) {
    this.name = name;
    this.startTime = options?.startTime || _performanceNow();
    this.detail = options?.detail;
  }
  get duration() {
    return _performanceNow() - this.startTime;
  }
  toJSON() {
    return {
      name: this.name,
      entryType: this.entryType,
      startTime: this.startTime,
      duration: this.duration,
      detail: this.detail
    };
  }
};
var PerformanceMark = class PerformanceMark2 extends PerformanceEntry {
  static {
    __name(this, "PerformanceMark");
  }
  entryType = "mark";
  constructor() {
    super(...arguments);
  }
  get duration() {
    return 0;
  }
};
var PerformanceMeasure = class extends PerformanceEntry {
  static {
    __name(this, "PerformanceMeasure");
  }
  entryType = "measure";
};
var PerformanceResourceTiming = class extends PerformanceEntry {
  static {
    __name(this, "PerformanceResourceTiming");
  }
  entryType = "resource";
  serverTiming = [];
  connectEnd = 0;
  connectStart = 0;
  decodedBodySize = 0;
  domainLookupEnd = 0;
  domainLookupStart = 0;
  encodedBodySize = 0;
  fetchStart = 0;
  initiatorType = "";
  name = "";
  nextHopProtocol = "";
  redirectEnd = 0;
  redirectStart = 0;
  requestStart = 0;
  responseEnd = 0;
  responseStart = 0;
  secureConnectionStart = 0;
  startTime = 0;
  transferSize = 0;
  workerStart = 0;
  responseStatus = 0;
};
var PerformanceObserverEntryList = class {
  static {
    __name(this, "PerformanceObserverEntryList");
  }
  __unenv__ = true;
  getEntries() {
    return [];
  }
  getEntriesByName(_name, _type) {
    return [];
  }
  getEntriesByType(type) {
    return [];
  }
};
var Performance = class {
  static {
    __name(this, "Performance");
  }
  __unenv__ = true;
  timeOrigin = _timeOrigin;
  eventCounts = /* @__PURE__ */ new Map();
  _entries = [];
  _resourceTimingBufferSize = 0;
  navigation = void 0;
  timing = void 0;
  timerify(_fn, _options) {
    throw createNotImplementedError("Performance.timerify");
  }
  get nodeTiming() {
    return nodeTiming;
  }
  eventLoopUtilization() {
    return {};
  }
  markResourceTiming() {
    return new PerformanceResourceTiming("");
  }
  onresourcetimingbufferfull = null;
  now() {
    if (this.timeOrigin === _timeOrigin) {
      return _performanceNow();
    }
    return Date.now() - this.timeOrigin;
  }
  clearMarks(markName) {
    this._entries = markName ? this._entries.filter((e) => e.name !== markName) : this._entries.filter((e) => e.entryType !== "mark");
  }
  clearMeasures(measureName) {
    this._entries = measureName ? this._entries.filter((e) => e.name !== measureName) : this._entries.filter((e) => e.entryType !== "measure");
  }
  clearResourceTimings() {
    this._entries = this._entries.filter((e) => e.entryType !== "resource" || e.entryType !== "navigation");
  }
  getEntries() {
    return this._entries;
  }
  getEntriesByName(name, type) {
    return this._entries.filter((e) => e.name === name && (!type || e.entryType === type));
  }
  getEntriesByType(type) {
    return this._entries.filter((e) => e.entryType === type);
  }
  mark(name, options) {
    const entry = new PerformanceMark(name, options);
    this._entries.push(entry);
    return entry;
  }
  measure(measureName, startOrMeasureOptions, endMark) {
    let start;
    let end;
    if (typeof startOrMeasureOptions === "string") {
      start = this.getEntriesByName(startOrMeasureOptions, "mark")[0]?.startTime;
      end = this.getEntriesByName(endMark, "mark")[0]?.startTime;
    } else {
      start = Number.parseFloat(startOrMeasureOptions?.start) || this.now();
      end = Number.parseFloat(startOrMeasureOptions?.end) || this.now();
    }
    const entry = new PerformanceMeasure(measureName, {
      startTime: start,
      detail: {
        start,
        end
      }
    });
    this._entries.push(entry);
    return entry;
  }
  setResourceTimingBufferSize(maxSize) {
    this._resourceTimingBufferSize = maxSize;
  }
  addEventListener(type, listener, options) {
    throw createNotImplementedError("Performance.addEventListener");
  }
  removeEventListener(type, listener, options) {
    throw createNotImplementedError("Performance.removeEventListener");
  }
  dispatchEvent(event) {
    throw createNotImplementedError("Performance.dispatchEvent");
  }
  toJSON() {
    return this;
  }
};
var PerformanceObserver = class {
  static {
    __name(this, "PerformanceObserver");
  }
  __unenv__ = true;
  static supportedEntryTypes = [];
  _callback = null;
  constructor(callback) {
    this._callback = callback;
  }
  takeRecords() {
    return [];
  }
  disconnect() {
    throw createNotImplementedError("PerformanceObserver.disconnect");
  }
  observe(options) {
    throw createNotImplementedError("PerformanceObserver.observe");
  }
  bind(fn) {
    return fn;
  }
  runInAsyncScope(fn, thisArg, ...args) {
    return fn.call(thisArg, ...args);
  }
  asyncId() {
    return 0;
  }
  triggerAsyncId() {
    return 0;
  }
  emitDestroy() {
    return this;
  }
};
var performance = globalThis.performance && "addEventListener" in globalThis.performance ? globalThis.performance : new Performance();

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/@cloudflare/unenv-preset/dist/runtime/polyfill/performance.mjs
if (!("__unenv__" in performance)) {
  const proto = Performance.prototype;
  for (const key of Object.getOwnPropertyNames(proto)) {
    if (key !== "constructor" && !(key in performance)) {
      const desc = Object.getOwnPropertyDescriptor(proto, key);
      if (desc) {
        Object.defineProperty(performance, key, desc);
      }
    }
  }
}
globalThis.performance = performance;
globalThis.Performance = Performance;
globalThis.PerformanceEntry = PerformanceEntry;
globalThis.PerformanceMark = PerformanceMark;
globalThis.PerformanceMeasure = PerformanceMeasure;
globalThis.PerformanceObserver = PerformanceObserver;
globalThis.PerformanceObserverEntryList = PerformanceObserverEntryList;
globalThis.PerformanceResourceTiming = PerformanceResourceTiming;

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/console.mjs
import { Writable } from "node:stream";

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/mock/noop.mjs
var noop_default = Object.assign(() => {
}, { __unenv__: true });

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/console.mjs
var _console = globalThis.console;
var _ignoreErrors = true;
var _stderr = new Writable();
var _stdout = new Writable();
var log = _console?.log ?? noop_default;
var info = _console?.info ?? log;
var trace = _console?.trace ?? info;
var debug = _console?.debug ?? log;
var table = _console?.table ?? log;
var error = _console?.error ?? log;
var warn = _console?.warn ?? error;
var createTask = _console?.createTask ?? /* @__PURE__ */ notImplemented("console.createTask");
var clear = _console?.clear ?? noop_default;
var count = _console?.count ?? noop_default;
var countReset = _console?.countReset ?? noop_default;
var dir = _console?.dir ?? noop_default;
var dirxml = _console?.dirxml ?? noop_default;
var group = _console?.group ?? noop_default;
var groupEnd = _console?.groupEnd ?? noop_default;
var groupCollapsed = _console?.groupCollapsed ?? noop_default;
var profile = _console?.profile ?? noop_default;
var profileEnd = _console?.profileEnd ?? noop_default;
var time = _console?.time ?? noop_default;
var timeEnd = _console?.timeEnd ?? noop_default;
var timeLog = _console?.timeLog ?? noop_default;
var timeStamp = _console?.timeStamp ?? noop_default;
var Console = _console?.Console ?? /* @__PURE__ */ notImplementedClass("console.Console");
var _times = /* @__PURE__ */ new Map();
var _stdoutErrorHandler = noop_default;
var _stderrErrorHandler = noop_default;

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/@cloudflare/unenv-preset/dist/runtime/node/console.mjs
var workerdConsole = globalThis["console"];
var {
  assert,
  clear: clear2,
  // @ts-expect-error undocumented public API
  context,
  count: count2,
  countReset: countReset2,
  // @ts-expect-error undocumented public API
  createTask: createTask2,
  debug: debug2,
  dir: dir2,
  dirxml: dirxml2,
  error: error2,
  group: group2,
  groupCollapsed: groupCollapsed2,
  groupEnd: groupEnd2,
  info: info2,
  log: log2,
  profile: profile2,
  profileEnd: profileEnd2,
  table: table2,
  time: time2,
  timeEnd: timeEnd2,
  timeLog: timeLog2,
  timeStamp: timeStamp2,
  trace: trace2,
  warn: warn2
} = workerdConsole;
Object.assign(workerdConsole, {
  Console,
  _ignoreErrors,
  _stderr,
  _stderrErrorHandler,
  _stdout,
  _stdoutErrorHandler,
  _times
});
var console_default = workerdConsole;

// ../../../AppData/Roaming/npm/node_modules/wrangler/_virtual_unenv_global_polyfill-@cloudflare-unenv-preset-node-console
globalThis.console = console_default;

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/internal/process/hrtime.mjs
var hrtime = /* @__PURE__ */ Object.assign(/* @__PURE__ */ __name(function hrtime2(startTime) {
  const now = Date.now();
  const seconds = Math.trunc(now / 1e3);
  const nanos = now % 1e3 * 1e6;
  if (startTime) {
    let diffSeconds = seconds - startTime[0];
    let diffNanos = nanos - startTime[0];
    if (diffNanos < 0) {
      diffSeconds = diffSeconds - 1;
      diffNanos = 1e9 + diffNanos;
    }
    return [diffSeconds, diffNanos];
  }
  return [seconds, nanos];
}, "hrtime"), { bigint: /* @__PURE__ */ __name(function bigint() {
  return BigInt(Date.now() * 1e6);
}, "bigint") });

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/internal/process/process.mjs
import { EventEmitter } from "node:events";

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/internal/tty/read-stream.mjs
var ReadStream = class {
  static {
    __name(this, "ReadStream");
  }
  fd;
  isRaw = false;
  isTTY = false;
  constructor(fd) {
    this.fd = fd;
  }
  setRawMode(mode) {
    this.isRaw = mode;
    return this;
  }
};

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/internal/tty/write-stream.mjs
var WriteStream = class {
  static {
    __name(this, "WriteStream");
  }
  fd;
  columns = 80;
  rows = 24;
  isTTY = false;
  constructor(fd) {
    this.fd = fd;
  }
  clearLine(dir3, callback) {
    callback && callback();
    return false;
  }
  clearScreenDown(callback) {
    callback && callback();
    return false;
  }
  cursorTo(x, y, callback) {
    callback && typeof callback === "function" && callback();
    return false;
  }
  moveCursor(dx, dy, callback) {
    callback && callback();
    return false;
  }
  getColorDepth(env2) {
    return 1;
  }
  hasColors(count3, env2) {
    return false;
  }
  getWindowSize() {
    return [this.columns, this.rows];
  }
  write(str, encoding, cb) {
    if (str instanceof Uint8Array) {
      str = new TextDecoder().decode(str);
    }
    try {
      console.log(str);
    } catch {
    }
    cb && typeof cb === "function" && cb();
    return false;
  }
};

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/internal/process/node-version.mjs
var NODE_VERSION = "22.14.0";

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/unenv/dist/runtime/node/internal/process/process.mjs
var Process = class _Process extends EventEmitter {
  static {
    __name(this, "Process");
  }
  env;
  hrtime;
  nextTick;
  constructor(impl) {
    super();
    this.env = impl.env;
    this.hrtime = impl.hrtime;
    this.nextTick = impl.nextTick;
    for (const prop of [...Object.getOwnPropertyNames(_Process.prototype), ...Object.getOwnPropertyNames(EventEmitter.prototype)]) {
      const value = this[prop];
      if (typeof value === "function") {
        this[prop] = value.bind(this);
      }
    }
  }
  // --- event emitter ---
  emitWarning(warning, type, code) {
    console.warn(`${code ? `[${code}] ` : ""}${type ? `${type}: ` : ""}${warning}`);
  }
  emit(...args) {
    return super.emit(...args);
  }
  listeners(eventName) {
    return super.listeners(eventName);
  }
  // --- stdio (lazy initializers) ---
  #stdin;
  #stdout;
  #stderr;
  get stdin() {
    return this.#stdin ??= new ReadStream(0);
  }
  get stdout() {
    return this.#stdout ??= new WriteStream(1);
  }
  get stderr() {
    return this.#stderr ??= new WriteStream(2);
  }
  // --- cwd ---
  #cwd = "/";
  chdir(cwd2) {
    this.#cwd = cwd2;
  }
  cwd() {
    return this.#cwd;
  }
  // --- dummy props and getters ---
  arch = "";
  platform = "";
  argv = [];
  argv0 = "";
  execArgv = [];
  execPath = "";
  title = "";
  pid = 200;
  ppid = 100;
  get version() {
    return `v${NODE_VERSION}`;
  }
  get versions() {
    return { node: NODE_VERSION };
  }
  get allowedNodeEnvironmentFlags() {
    return /* @__PURE__ */ new Set();
  }
  get sourceMapsEnabled() {
    return false;
  }
  get debugPort() {
    return 0;
  }
  get throwDeprecation() {
    return false;
  }
  get traceDeprecation() {
    return false;
  }
  get features() {
    return {};
  }
  get release() {
    return {};
  }
  get connected() {
    return false;
  }
  get config() {
    return {};
  }
  get moduleLoadList() {
    return [];
  }
  constrainedMemory() {
    return 0;
  }
  availableMemory() {
    return 0;
  }
  uptime() {
    return 0;
  }
  resourceUsage() {
    return {};
  }
  // --- noop methods ---
  ref() {
  }
  unref() {
  }
  // --- unimplemented methods ---
  umask() {
    throw createNotImplementedError("process.umask");
  }
  getBuiltinModule() {
    return void 0;
  }
  getActiveResourcesInfo() {
    throw createNotImplementedError("process.getActiveResourcesInfo");
  }
  exit() {
    throw createNotImplementedError("process.exit");
  }
  reallyExit() {
    throw createNotImplementedError("process.reallyExit");
  }
  kill() {
    throw createNotImplementedError("process.kill");
  }
  abort() {
    throw createNotImplementedError("process.abort");
  }
  dlopen() {
    throw createNotImplementedError("process.dlopen");
  }
  setSourceMapsEnabled() {
    throw createNotImplementedError("process.setSourceMapsEnabled");
  }
  loadEnvFile() {
    throw createNotImplementedError("process.loadEnvFile");
  }
  disconnect() {
    throw createNotImplementedError("process.disconnect");
  }
  cpuUsage() {
    throw createNotImplementedError("process.cpuUsage");
  }
  setUncaughtExceptionCaptureCallback() {
    throw createNotImplementedError("process.setUncaughtExceptionCaptureCallback");
  }
  hasUncaughtExceptionCaptureCallback() {
    throw createNotImplementedError("process.hasUncaughtExceptionCaptureCallback");
  }
  initgroups() {
    throw createNotImplementedError("process.initgroups");
  }
  openStdin() {
    throw createNotImplementedError("process.openStdin");
  }
  assert() {
    throw createNotImplementedError("process.assert");
  }
  binding() {
    throw createNotImplementedError("process.binding");
  }
  // --- attached interfaces ---
  permission = { has: /* @__PURE__ */ notImplemented("process.permission.has") };
  report = {
    directory: "",
    filename: "",
    signal: "SIGUSR2",
    compact: false,
    reportOnFatalError: false,
    reportOnSignal: false,
    reportOnUncaughtException: false,
    getReport: /* @__PURE__ */ notImplemented("process.report.getReport"),
    writeReport: /* @__PURE__ */ notImplemented("process.report.writeReport")
  };
  finalization = {
    register: /* @__PURE__ */ notImplemented("process.finalization.register"),
    unregister: /* @__PURE__ */ notImplemented("process.finalization.unregister"),
    registerBeforeExit: /* @__PURE__ */ notImplemented("process.finalization.registerBeforeExit")
  };
  memoryUsage = Object.assign(() => ({
    arrayBuffers: 0,
    rss: 0,
    external: 0,
    heapTotal: 0,
    heapUsed: 0
  }), { rss: /* @__PURE__ */ __name(() => 0, "rss") });
  // --- undefined props ---
  mainModule = void 0;
  domain = void 0;
  // optional
  send = void 0;
  exitCode = void 0;
  channel = void 0;
  getegid = void 0;
  geteuid = void 0;
  getgid = void 0;
  getgroups = void 0;
  getuid = void 0;
  setegid = void 0;
  seteuid = void 0;
  setgid = void 0;
  setgroups = void 0;
  setuid = void 0;
  // internals
  _events = void 0;
  _eventsCount = void 0;
  _exiting = void 0;
  _maxListeners = void 0;
  _debugEnd = void 0;
  _debugProcess = void 0;
  _fatalException = void 0;
  _getActiveHandles = void 0;
  _getActiveRequests = void 0;
  _kill = void 0;
  _preload_modules = void 0;
  _rawDebug = void 0;
  _startProfilerIdleNotifier = void 0;
  _stopProfilerIdleNotifier = void 0;
  _tickCallback = void 0;
  _disconnect = void 0;
  _handleQueue = void 0;
  _pendingMessage = void 0;
  _channel = void 0;
  _send = void 0;
  _linkedBinding = void 0;
};

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/@cloudflare/unenv-preset/dist/runtime/node/process.mjs
var globalProcess = globalThis["process"];
var getBuiltinModule = globalProcess.getBuiltinModule;
var workerdProcess = getBuiltinModule("node:process");
var unenvProcess = new Process({
  env: globalProcess.env,
  hrtime,
  // `nextTick` is available from workerd process v1
  nextTick: workerdProcess.nextTick
});
var { exit, features, platform } = workerdProcess;
var {
  _channel,
  _debugEnd,
  _debugProcess,
  _disconnect,
  _events,
  _eventsCount,
  _exiting,
  _fatalException,
  _getActiveHandles,
  _getActiveRequests,
  _handleQueue,
  _kill,
  _linkedBinding,
  _maxListeners,
  _pendingMessage,
  _preload_modules,
  _rawDebug,
  _send,
  _startProfilerIdleNotifier,
  _stopProfilerIdleNotifier,
  _tickCallback,
  abort,
  addListener,
  allowedNodeEnvironmentFlags,
  arch,
  argv,
  argv0,
  assert: assert2,
  availableMemory,
  binding,
  channel,
  chdir,
  config,
  connected,
  constrainedMemory,
  cpuUsage,
  cwd,
  debugPort,
  disconnect,
  dlopen,
  domain,
  emit,
  emitWarning,
  env,
  eventNames,
  execArgv,
  execPath,
  exitCode,
  finalization,
  getActiveResourcesInfo,
  getegid,
  geteuid,
  getgid,
  getgroups,
  getMaxListeners,
  getuid,
  hasUncaughtExceptionCaptureCallback,
  hrtime: hrtime3,
  initgroups,
  kill,
  listenerCount,
  listeners,
  loadEnvFile,
  mainModule,
  memoryUsage,
  moduleLoadList,
  nextTick,
  off,
  on,
  once,
  openStdin,
  permission,
  pid,
  ppid,
  prependListener,
  prependOnceListener,
  rawListeners,
  reallyExit,
  ref,
  release,
  removeAllListeners,
  removeListener,
  report,
  resourceUsage,
  send,
  setegid,
  seteuid,
  setgid,
  setgroups,
  setMaxListeners,
  setSourceMapsEnabled,
  setuid,
  setUncaughtExceptionCaptureCallback,
  sourceMapsEnabled,
  stderr,
  stdin,
  stdout,
  throwDeprecation,
  title,
  traceDeprecation,
  umask,
  unref,
  uptime,
  version,
  versions
} = unenvProcess;
var _process = {
  abort,
  addListener,
  allowedNodeEnvironmentFlags,
  hasUncaughtExceptionCaptureCallback,
  setUncaughtExceptionCaptureCallback,
  loadEnvFile,
  sourceMapsEnabled,
  arch,
  argv,
  argv0,
  chdir,
  config,
  connected,
  constrainedMemory,
  availableMemory,
  cpuUsage,
  cwd,
  debugPort,
  dlopen,
  disconnect,
  emit,
  emitWarning,
  env,
  eventNames,
  execArgv,
  execPath,
  exit,
  finalization,
  features,
  getBuiltinModule,
  getActiveResourcesInfo,
  getMaxListeners,
  hrtime: hrtime3,
  kill,
  listeners,
  listenerCount,
  memoryUsage,
  nextTick,
  on,
  off,
  once,
  pid,
  platform,
  ppid,
  prependListener,
  prependOnceListener,
  rawListeners,
  release,
  removeAllListeners,
  removeListener,
  report,
  resourceUsage,
  setMaxListeners,
  setSourceMapsEnabled,
  stderr,
  stdin,
  stdout,
  title,
  throwDeprecation,
  traceDeprecation,
  umask,
  uptime,
  version,
  versions,
  // @ts-expect-error old API
  domain,
  initgroups,
  moduleLoadList,
  reallyExit,
  openStdin,
  assert: assert2,
  binding,
  send,
  exitCode,
  channel,
  getegid,
  geteuid,
  getgid,
  getgroups,
  getuid,
  setegid,
  seteuid,
  setgid,
  setgroups,
  setuid,
  permission,
  mainModule,
  _events,
  _eventsCount,
  _exiting,
  _maxListeners,
  _debugEnd,
  _debugProcess,
  _fatalException,
  _getActiveHandles,
  _getActiveRequests,
  _kill,
  _preload_modules,
  _rawDebug,
  _startProfilerIdleNotifier,
  _stopProfilerIdleNotifier,
  _tickCallback,
  _disconnect,
  _handleQueue,
  _pendingMessage,
  _channel,
  _send,
  _linkedBinding
};
var process_default = _process;

// ../../../AppData/Roaming/npm/node_modules/wrangler/_virtual_unenv_global_polyfill-@cloudflare-unenv-preset-node-process
globalThis.process = process_default;

// api/clicks.js
function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store"
    }
  });
}
__name(jsonResponse, "jsonResponse");
async function onRequestGet(context2) {
  const { request, env: env2 } = context2;
  const token = env2.ADMIN_API_TOKEN || env2.DIGEST_API_SECRET;
  if (!token || !env2.SUBSCRIBERS_DB) {
    return jsonResponse({ ok: false, error: "Not configured" }, 500);
  }
  const auth = request.headers.get("authorization") || "";
  if (auth !== `Bearer ${token}`) {
    return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
  }
  try {
    const summary = await env2.SUBSCRIBERS_DB.prepare(
      `SELECT
         slug,
         community,
         channel,
         SUM(CASE WHEN is_bot = 0 THEN 1 ELSE 0 END) AS human_clicks,
         SUM(CASE WHEN is_bot = 1 THEN 1 ELSE 0 END) AS bot_clicks,
         COUNT(*) AS total_hits,
         MIN(clicked_at) AS first_click,
         MAX(clicked_at) AS last_click
       FROM link_clicks
       GROUP BY slug, community, channel
       ORDER BY human_clicks DESC, last_click DESC`
    ).all();
    const recent = await env2.SUBSCRIBERS_DB.prepare(
      `SELECT slug, community, channel, is_bot, cf_city, cf_region, referer, clicked_at
       FROM link_clicks
       ORDER BY id DESC
       LIMIT 50`
    ).all();
    return jsonResponse({
      ok: true,
      by_slug: summary.results || [],
      recent: recent.results || []
    });
  } catch (err) {
    if (String(err).includes("no such table")) {
      return jsonResponse({ ok: true, by_slug: [], recent: [] });
    }
    return jsonResponse({ ok: false, error: String(err) }, 500);
  }
}
__name(onRequestGet, "onRequestGet");

// api/health.js
async function onRequestGet2(context2) {
  const origin = new URL(context2.request.url).origin;
  const maxStaleHours = Number(context2.env?.MAX_STALE_HOURS || 36);
  try {
    const res = await fetch(`${origin}/data/health_status.json`, {
      cf: { cacheTtl: 60 }
    });
    if (!res.ok) {
      return new Response(
        JSON.stringify({ healthy: false, error: "health_status.json missing", status_code: res.status }),
        { status: 503, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } }
      );
    }
    const report2 = await res.json();
    const checkedMs = Date.parse(report2.checked_at || "");
    const ageHours = Number.isFinite(checkedMs) ? Math.round((Date.now() - checkedMs) / 36e5 * 100) / 100 : null;
    const stale = ageHours === null || ageHours > maxStaleHours;
    const healthy = Boolean(report2.healthy) && !stale;
    return new Response(
      JSON.stringify({
        ...report2,
        edge_age_hours: ageHours,
        stale,
        healthy
      }),
      {
        status: healthy ? 200 : 503,
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "no-store"
        }
      }
    );
  } catch (err) {
    return new Response(
      JSON.stringify({ healthy: false, error: String(err) }),
      { status: 503, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } }
    );
  }
}
__name(onRequestGet2, "onRequestGet");

// api/intake.js
function jsonResponse2(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store"
    }
  });
}
__name(jsonResponse2, "jsonResponse");
async function sha256Hex(input) {
  const bytes = new TextEncoder().encode(input);
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
__name(sha256Hex, "sha256Hex");
function isAuthorized(request, env2) {
  const token = env2.ADMIN_API_TOKEN || env2.DIGEST_API_SECRET;
  if (!token) return false;
  const auth = request.headers.get("Authorization") || "";
  return auth === `Bearer ${token}`;
}
__name(isAuthorized, "isAuthorized");
async function ensureIntakeTable(db) {
  await db.prepare(
    `CREATE TABLE IF NOT EXISTS intake_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_type TEXT NOT NULL CHECK (request_type IN ('jurisdiction_request', 'data_fix')),
        jurisdiction_id TEXT NOT NULL,
        jurisdiction_name TEXT DEFAULT '',
        component TEXT DEFAULT 'general',
        details TEXT DEFAULT '',
        reporter_email TEXT DEFAULT '',
        ip_hash TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'queued', 'resolved', 'dismissed')),
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
      )`
  ).run();
}
__name(ensureIntakeTable, "ensureIntakeTable");
async function onRequestPost(context2) {
  try {
    const { request, env: env2 } = context2;
    if (!env2.SUBSCRIBERS_DB) {
      return jsonResponse2({ error: "D1 database binding SUBSCRIBERS_DB not configured." }, 503);
    }
    let body;
    try {
      body = await request.json();
    } catch {
      return jsonResponse2({ error: "Invalid JSON payload." }, 400);
    }
    if (body.website_hp && String(body.website_hp).trim() !== "") {
      return jsonResponse2({ ok: true, id: 0 }, 201);
    }
    const requestType = body.request_type === "data_fix" ? "data_fix" : "jurisdiction_request";
    const jurisdictionId = String(body.jurisdiction_id || "").trim().slice(0, 160);
    const jurisdictionName = String(body.jurisdiction_name || "").trim().slice(0, 140);
    const component = String(body.component || "general").trim().slice(0, 60);
    const details = String(body.details || "").trim().slice(0, 1500);
    const reporterEmail = String(body.reporter_email || "").trim().slice(0, 160);
    if (!jurisdictionId) {
      return jsonResponse2({ error: "jurisdiction_id is required." }, 400);
    }
    if (env2.TURNSTILE_SECRET_KEY) {
      const tsToken = String(body.turnstile_token || "");
      if (!tsToken) return jsonResponse2({ error: "Verification token missing." }, 400);
      const verifyRes = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ secret: env2.TURNSTILE_SECRET_KEY, response: tsToken })
      });
      const verifyJson = await verifyRes.json();
      if (!verifyJson.success) {
        return jsonResponse2({ error: "Bot verification failed." }, 403);
      }
    }
    await ensureIntakeTable(env2.SUBSCRIBERS_DB);
    const clientIp = request.headers.get("CF-Connecting-IP") || "unknown";
    const ipHash = await sha256Hex(`${clientIp}|${env2.IP_HASH_SALT || "civicpulse"}`);
    const recent = await env2.SUBSCRIBERS_DB.prepare(
      "SELECT COUNT(*) AS cnt FROM intake_requests WHERE ip_hash = ? AND created_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 hour')"
    ).bind(ipHash).first();
    if (recent && Number(recent.cnt) >= 5) {
      return jsonResponse2({ error: "Rate limit reached. Please try again later." }, 429);
    }
    const result = await env2.SUBSCRIBERS_DB.prepare(
      `INSERT INTO intake_requests
        (request_type, jurisdiction_id, jurisdiction_name, component, details, reporter_email, ip_hash, status)
       VALUES (?, ?, ?, ?, ?, ?, ?, 'open')`
    ).bind(requestType, jurisdictionId, jurisdictionName, component, details, reporterEmail, ipHash).run();
    return jsonResponse2({ ok: true, id: result.meta?.last_row_id || null }, 201);
  } catch (err) {
    return jsonResponse2({ error: `Intake error: ${err && err.message ? err.message : String(err)}` }, 500);
  }
}
__name(onRequestPost, "onRequestPost");
async function onRequestGet3(context2) {
  try {
    const { request, env: env2 } = context2;
    if (!isAuthorized(request, env2)) {
      return jsonResponse2({ error: "Unauthorized" }, 401);
    }
    if (!env2.SUBSCRIBERS_DB) {
      return jsonResponse2({ error: "D1 database binding SUBSCRIBERS_DB not configured." }, 503);
    }
    await ensureIntakeTable(env2.SUBSCRIBERS_DB);
    const url = new URL(request.url);
    const status = url.searchParams.get("status") || "open";
    const limit = Math.min(200, Math.max(1, Number(url.searchParams.get("limit") || 50)));
    const rows = await env2.SUBSCRIBERS_DB.prepare(
      `SELECT id, request_type, jurisdiction_id, jurisdiction_name, component, details, reporter_email, status, created_at
       FROM intake_requests WHERE status = ? ORDER BY created_at ASC LIMIT ?`
    ).bind(status, limit).all();
    return jsonResponse2({ requests: rows.results || [] }, 200);
  } catch (err) {
    return jsonResponse2({ error: `Intake GET error: ${err && err.message ? err.message : String(err)}` }, 500);
  }
}
__name(onRequestGet3, "onRequestGet");
async function onRequestPatch(context2) {
  try {
    const { request, env: env2 } = context2;
    if (!isAuthorized(request, env2)) {
      return jsonResponse2({ error: "Unauthorized" }, 401);
    }
    if (!env2.SUBSCRIBERS_DB) {
      return jsonResponse2({ error: "D1 database binding SUBSCRIBERS_DB not configured." }, 503);
    }
    await ensureIntakeTable(env2.SUBSCRIBERS_DB);
    const body = await request.json().catch(() => ({}));
    const id = Number(body.id || 0);
    const status = String(body.status || "");
    if (!id || !["open", "queued", "resolved", "dismissed"].includes(status)) {
      return jsonResponse2({ error: "Valid id and status required." }, 400);
    }
    await env2.SUBSCRIBERS_DB.prepare(
      "UPDATE intake_requests SET status = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?"
    ).bind(status, id).run();
    return jsonResponse2({ ok: true, id, status }, 200);
  } catch (err) {
    return jsonResponse2({ error: `Intake PATCH error: ${err && err.message ? err.message : String(err)}` }, 500);
  }
}
__name(onRequestPatch, "onRequestPatch");

// api/subscribe.js
var EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
function jsonResp(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store"
    }
  });
}
__name(jsonResp, "jsonResp");
async function ensureSchema(db) {
  await db.exec(
    "CREATE TABLE IF NOT EXISTS subscribers (id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT NOT NULL UNIQUE,jurisdictions_json TEXT NOT NULL DEFAULT '[]',frequency TEXT NOT NULL DEFAULT 'weekly',unsubscribe_token TEXT NOT NULL UNIQUE,active INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL DEFAULT (datetime('now')),updated_at TEXT NOT NULL DEFAULT (datetime('now')));"
  );
}
__name(ensureSchema, "ensureSchema");
async function onRequestPost2(context2) {
  const { request, env: env2 } = context2;
  if (!env2.SUBSCRIBERS_DB) {
    return jsonResp(
      {
        ok: false,
        error: "Email alert storage (SUBSCRIBERS_DB) is not bound on Cloudflare Pages yet. Attach your free D1 database in Pages Settings -> Bindings."
      },
      503
    );
  }
  let payload;
  try {
    payload = await request.json();
  } catch {
    return jsonResp({ ok: false, error: "Invalid JSON payload." }, 400);
  }
  const email = String(payload?.email || "").trim().toLowerCase();
  if (!EMAIL_RE.test(email) || email.length > 254) {
    return jsonResp({ ok: false, error: "Please enter a valid email address." }, 400);
  }
  const rawJurs = Array.isArray(payload?.jurisdiction_ids) ? payload.jurisdiction_ids : [];
  const jurisdictionIds = Array.from(
    new Set(
      rawJurs.map((x) => String(x || "").trim()).filter((x) => x.startsWith("ocd-division/") && x.length < 160)
    )
  ).slice(0, 25);
  if (jurisdictionIds.length === 0) {
    return jsonResp(
      { ok: false, error: "Select at least one Colorado jurisdiction to follow." },
      400
    );
  }
  const frequency = payload?.frequency === "before_vote" ? "before_vote" : "weekly";
  const jurNames = Array.isArray(payload?.jurisdiction_names) ? payload.jurisdiction_names.map((n) => String(n || "").slice(0, 80)).filter(Boolean) : [];
  try {
    await ensureSchema(env2.SUBSCRIBERS_DB);
    const existing = await env2.SUBSCRIBERS_DB.prepare(
      "SELECT unsubscribe_token FROM subscribers WHERE email = ?"
    ).bind(email).first();
    const token = existing?.unsubscribe_token || crypto.randomUUID();
    await env2.SUBSCRIBERS_DB.prepare(
      `INSERT INTO subscribers (email, jurisdictions_json, frequency, unsubscribe_token, active, created_at, updated_at)
       VALUES (?, ?, ?, ?, 1, datetime('now'), datetime('now'))
       ON CONFLICT(email) DO UPDATE SET
         jurisdictions_json = excluded.jurisdictions_json,
         frequency = excluded.frequency,
         active = 1,
         updated_at = datetime('now')`
    ).bind(email, JSON.stringify(jurisdictionIds), frequency, token).run();
    let confirmationSent = false;
    if (env2.RESEND_API_KEY) {
      const origin = new URL(request.url).origin;
      const unsubUrl = `${origin}/api/unsubscribe?token=${encodeURIComponent(token)}`;
      const fromAddr = env2.FROM_EMAIL || "CivicPulse Alerts <onboarding@resend.dev>";
      const listHtml = (jurNames.length ? jurNames : jurisdictionIds).map((n) => `<li>${n.replace(/</g, "&lt;")}</li>`).join("");
      try {
        const res = await fetch("https://api.resend.com/emails", {
          method: "POST",
          headers: {
            Authorization: `Bearer ${env2.RESEND_API_KEY}`,
            "Content-Type": "application/json"
          },
          body: JSON.stringify({
            from: fromAddr,
            to: [email],
            subject: "You're subscribed to CivicPulse Colorado Alerts",
            headers: {
              "List-Unsubscribe": `<${unsubUrl}>`,
              "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"
            },
            html: `
              <div style="font-family:system-ui,-apple-system,sans-serif;max-width:600px;margin:0 auto;color:#142834;background:#faf5eb;padding:24px;border-radius:12px;">
                <h2 style="margin:0 0 8px;color:#1b3b4e;">CivicPulse Email Alerts Active</h2>
                <p style="font-size:14px;line-height:1.5;">You will receive ${frequency === "before_vote" ? "upcoming agenda briefings before votes" : "a weekly digest of upcoming agendas &amp; key roll-call votes"} for:</p>
                <ul style="font-size:14px;line-height:1.6;">${listHtml}</ul>
                <p style="font-size:13px;color:#366a8a;">
                  <a href="${origin}" style="color:#1b3b4e;font-weight:bold;">Open CivicPulse Explorer &rarr;</a>
                </p>
                <hr style="border:none;border-top:1px solid #d6c7ac;margin:20px 0;" />
                <p style="font-size:12px;color:#64748b;">
                  Free, nonpartisan Colorado public-record alerts.
                  <a href="${unsubUrl}" style="color:#c67749;">Unsubscribe in 1 click</a>.
                </p>
              </div>
            `
          })
        });
        confirmationSent = res.ok;
      } catch {
      }
    }
    return jsonResp({
      ok: true,
      updated: Boolean(existing),
      subscribed_count: jurisdictionIds.length,
      frequency,
      confirmation_sent: confirmationSent,
      message: existing ? `Updated your alert preferences for ${jurisdictionIds.length} jurisdiction${jurisdictionIds.length === 1 ? "" : "s"}.` : `Subscribed! You'll receive alerts for ${jurisdictionIds.length} jurisdiction${jurisdictionIds.length === 1 ? "" : "s"}.`
    });
  } catch (err) {
    return jsonResp({ ok: false, error: `Could not save subscription: ${err.message}` }, 500);
  }
}
__name(onRequestPost2, "onRequestPost");

// api/subscribers.js
async function onRequestGet4(context2) {
  const { request, env: env2 } = context2;
  if (!env2.DIGEST_API_SECRET || !env2.SUBSCRIBERS_DB) {
    return new Response(JSON.stringify({ ok: false, error: "Not configured" }), {
      status: 503,
      headers: { "Content-Type": "application/json" }
    });
  }
  const auth = request.headers.get("Authorization") || "";
  if (auth !== `Bearer ${env2.DIGEST_API_SECRET}`) {
    return new Response(JSON.stringify({ ok: false, error: "Unauthorized" }), {
      status: 401,
      headers: { "Content-Type": "application/json" }
    });
  }
  const { results } = await env2.SUBSCRIBERS_DB.prepare(
    "SELECT id, email, jurisdictions_json, frequency, unsubscribe_token FROM subscribers WHERE active = 1"
  ).all();
  const subscribers = (results || []).map((r) => {
    let jurs = [];
    try {
      jurs = JSON.parse(r.jurisdictions_json || "[]");
    } catch {
      jurs = [];
    }
    return {
      id: r.id,
      email: r.email,
      jurisdiction_ids: jurs,
      frequency: r.frequency || "weekly",
      unsubscribe_token: r.unsubscribe_token
    };
  });
  return new Response(JSON.stringify({ ok: true, count: subscribers.length, subscribers }), {
    status: 200,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" }
  });
}
__name(onRequestGet4, "onRequestGet");

// api/unsubscribe.js
function renderHtml(title2, message, origin) {
  return new Response(
    `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>${title2} \u2014 CivicPulse</title>
</head>
<body style="font-family:system-ui,-apple-system,sans-serif;background:#faf5eb;color:#142834;margin:0;padding:40px 16px;">
  <div style="max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #d6c7ac;border-radius:16px;padding:28px;">
    <div style="font-weight:700;font-size:12px;letter-spacing:0.08em;text-transform:uppercase;color:#366a8a;">CivicPulse Alerts</div>
    <h1 style="margin:8px 0 12px;font-size:22px;color:#1b3b4e;">${title2}</h1>
    <p style="font-size:14px;line-height:1.6;color:#334155;">${message}</p>
    <p style="margin-top:20px;">
      <a href="${origin}" style="display:inline-block;padding:10px 16px;border-radius:10px;background:#1b3b4e;color:#faf5eb;text-decoration:none;font-size:13px;font-weight:600;">Return to CivicPulse</a>
    </p>
  </div>
</body>
</html>`,
    { status: 200, headers: { "Content-Type": "text/html; charset=utf-8" } }
  );
}
__name(renderHtml, "renderHtml");
async function deactivateToken(env2, token) {
  if (!env2.SUBSCRIBERS_DB || !token) return false;
  const res = await env2.SUBSCRIBERS_DB.prepare(
    "UPDATE subscribers SET active = 0, updated_at = datetime('now') WHERE unsubscribe_token = ?"
  ).bind(token).run();
  return Boolean(res?.meta?.changes > 0);
}
__name(deactivateToken, "deactivateToken");
async function onRequestGet5(context2) {
  const url = new URL(context2.request.url);
  const token = (url.searchParams.get("token") || "").trim();
  if (!token) {
    return renderHtml("Invalid Unsubscribe Link", "No unsubscribe token was provided.", url.origin);
  }
  await deactivateToken(context2.env, token);
  return renderHtml(
    "You Are Unsubscribed",
    "You have been removed from CivicPulse email alerts. You can re-subscribe anytime from the CivicPulse Explorer.",
    url.origin
  );
}
__name(onRequestGet5, "onRequestGet");
async function onRequestPost3(context2) {
  const url = new URL(context2.request.url);
  const token = (url.searchParams.get("token") || "").trim();
  await deactivateToken(context2.env, token);
  return new Response(JSON.stringify({ ok: true, unsubscribed: true }), {
    status: 200,
    headers: { "Content-Type": "application/json" }
  });
}
__name(onRequestPost3, "onRequestPost");

// go/[slug].js
var COMMUNITY_PRESETS = {
  denver: [
    "ocd-division/country:us/state:co/place:denver"
  ],
  cs: [
    "ocd-division/country:us/state:co/place:colorado_springs"
  ],
  cos: [
    "ocd-division/country:us/state:co/place:colorado_springs"
  ],
  springs: [
    "ocd-division/country:us/state:co/place:colorado_springs"
  ],
  foco: [
    "ocd-division/country:us/state:co/place:fort_collins",
    "ocd-division/country:us/state:co/school_district:poudre_r1"
  ],
  fortcollins: [
    "ocd-division/country:us/state:co/place:fort_collins",
    "ocd-division/country:us/state:co/school_district:poudre_r1"
  ],
  boulder: [
    "ocd-division/country:us/state:co/place:boulder",
    "ocd-division/country:us/state:co/county:boulder",
    "ocd-division/country:us/state:co/school_district:boulder_valley_re2"
  ]
};
var BOT_RE = /bot|crawl|spider|slurp|preview|facebookexternalhit|twitterbot|slackbot|discordbot|whatsapp|linkedinbot|applebot|telegrambot|embedly|quora|pinterest|headless|curl|wget|python-requests/i;
async function ensureClicksTable(db) {
  await db.prepare(
    `CREATE TABLE IF NOT EXISTS link_clicks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL,
        community TEXT NOT NULL,
        channel TEXT NOT NULL,
        is_bot INTEGER NOT NULL DEFAULT 0,
        referer TEXT DEFAULT '',
        cf_city TEXT DEFAULT '',
        cf_region TEXT DEFAULT '',
        user_agent TEXT DEFAULT '',
        clicked_at TEXT NOT NULL DEFAULT (datetime('now'))
      )`
  ).run();
  await db.prepare(
    `CREATE INDEX IF NOT EXISTS idx_link_clicks_slug_time
       ON link_clicks(slug, clicked_at DESC)`
  ).run();
}
__name(ensureClicksTable, "ensureClicksTable");
async function onRequestGet6(context2) {
  const { params, request, env: env2, waitUntil } = context2;
  const rawSlug = String(params.slug || "").trim().toLowerCase().replace(/[^a-z0-9_-]/g, "");
  const parts = rawSlug.split("-");
  const prefix = parts[0] || "";
  const channel2 = parts.slice(1).join("-") || "direct";
  const jurIds = COMMUNITY_PRESETS[prefix];
  const origin = new URL(request.url).origin;
  if (!jurIds) {
    return Response.redirect(origin + "/", 302);
  }
  const ua = request.headers.get("user-agent") || "";
  const referer = request.headers.get("referer") || "";
  const cf = request.cf || {};
  const isBot = BOT_RE.test(ua) ? 1 : 0;
  if (env2.SUBSCRIBERS_DB) {
    const logPromise = (async () => {
      try {
        await ensureClicksTable(env2.SUBSCRIBERS_DB);
        await env2.SUBSCRIBERS_DB.prepare(
          `INSERT INTO link_clicks
            (slug, community, channel, is_bot, referer, cf_city, cf_region, user_agent)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)`
        ).bind(
          rawSlug,
          prefix,
          channel2,
          isBot,
          referer.slice(0, 300),
          String(cf.city || "").slice(0, 80),
          String(cf.region || "").slice(0, 80),
          ua.slice(0, 200)
        ).run();
      } catch (err) {
        console.error("link_clicks insert failed:", err);
      }
    })();
    if (typeof waitUntil === "function") {
      waitUntil(logPromise);
    } else {
      await logPromise;
    }
  }
  const dest = new URL(origin + "/");
  dest.searchParams.set("jur", jurIds.join(","));
  dest.searchParams.set("src", rawSlug);
  return new Response(null, {
    status: 302,
    headers: {
      Location: dest.toString(),
      "Cache-Control": "no-store, no-cache, must-revalidate"
    }
  });
}
__name(onRequestGet6, "onRequestGet");

// ../.wrangler/tmp/pages-jgA35K/functionsRoutes-0.5530883687864124.mjs
var routes = [
  {
    routePath: "/api/clicks",
    mountPath: "/api",
    method: "GET",
    middlewares: [],
    modules: [onRequestGet]
  },
  {
    routePath: "/api/health",
    mountPath: "/api",
    method: "GET",
    middlewares: [],
    modules: [onRequestGet2]
  },
  {
    routePath: "/api/intake",
    mountPath: "/api",
    method: "GET",
    middlewares: [],
    modules: [onRequestGet3]
  },
  {
    routePath: "/api/intake",
    mountPath: "/api",
    method: "PATCH",
    middlewares: [],
    modules: [onRequestPatch]
  },
  {
    routePath: "/api/intake",
    mountPath: "/api",
    method: "POST",
    middlewares: [],
    modules: [onRequestPost]
  },
  {
    routePath: "/api/subscribe",
    mountPath: "/api",
    method: "POST",
    middlewares: [],
    modules: [onRequestPost2]
  },
  {
    routePath: "/api/subscribers",
    mountPath: "/api",
    method: "GET",
    middlewares: [],
    modules: [onRequestGet4]
  },
  {
    routePath: "/api/unsubscribe",
    mountPath: "/api",
    method: "GET",
    middlewares: [],
    modules: [onRequestGet5]
  },
  {
    routePath: "/api/unsubscribe",
    mountPath: "/api",
    method: "POST",
    middlewares: [],
    modules: [onRequestPost3]
  },
  {
    routePath: "/go/:slug",
    mountPath: "/go",
    method: "GET",
    middlewares: [],
    modules: [onRequestGet6]
  }
];

// ../../../AppData/Roaming/npm/node_modules/wrangler/node_modules/path-to-regexp/dist.es2015/index.js
function lexer(str) {
  var tokens = [];
  var i = 0;
  while (i < str.length) {
    var char = str[i];
    if (char === "*" || char === "+" || char === "?") {
      tokens.push({ type: "MODIFIER", index: i, value: str[i++] });
      continue;
    }
    if (char === "\\") {
      tokens.push({ type: "ESCAPED_CHAR", index: i++, value: str[i++] });
      continue;
    }
    if (char === "{") {
      tokens.push({ type: "OPEN", index: i, value: str[i++] });
      continue;
    }
    if (char === "}") {
      tokens.push({ type: "CLOSE", index: i, value: str[i++] });
      continue;
    }
    if (char === ":") {
      var name = "";
      var j = i + 1;
      while (j < str.length) {
        var code = str.charCodeAt(j);
        if (
          // `0-9`
          code >= 48 && code <= 57 || // `A-Z`
          code >= 65 && code <= 90 || // `a-z`
          code >= 97 && code <= 122 || // `_`
          code === 95
        ) {
          name += str[j++];
          continue;
        }
        break;
      }
      if (!name)
        throw new TypeError("Missing parameter name at ".concat(i));
      tokens.push({ type: "NAME", index: i, value: name });
      i = j;
      continue;
    }
    if (char === "(") {
      var count3 = 1;
      var pattern = "";
      var j = i + 1;
      if (str[j] === "?") {
        throw new TypeError('Pattern cannot start with "?" at '.concat(j));
      }
      while (j < str.length) {
        if (str[j] === "\\") {
          pattern += str[j++] + str[j++];
          continue;
        }
        if (str[j] === ")") {
          count3--;
          if (count3 === 0) {
            j++;
            break;
          }
        } else if (str[j] === "(") {
          count3++;
          if (str[j + 1] !== "?") {
            throw new TypeError("Capturing groups are not allowed at ".concat(j));
          }
        }
        pattern += str[j++];
      }
      if (count3)
        throw new TypeError("Unbalanced pattern at ".concat(i));
      if (!pattern)
        throw new TypeError("Missing pattern at ".concat(i));
      tokens.push({ type: "PATTERN", index: i, value: pattern });
      i = j;
      continue;
    }
    tokens.push({ type: "CHAR", index: i, value: str[i++] });
  }
  tokens.push({ type: "END", index: i, value: "" });
  return tokens;
}
__name(lexer, "lexer");
function parse(str, options) {
  if (options === void 0) {
    options = {};
  }
  var tokens = lexer(str);
  var _a = options.prefixes, prefixes = _a === void 0 ? "./" : _a, _b = options.delimiter, delimiter = _b === void 0 ? "/#?" : _b;
  var result = [];
  var key = 0;
  var i = 0;
  var path = "";
  var tryConsume = /* @__PURE__ */ __name(function(type) {
    if (i < tokens.length && tokens[i].type === type)
      return tokens[i++].value;
  }, "tryConsume");
  var mustConsume = /* @__PURE__ */ __name(function(type) {
    var value2 = tryConsume(type);
    if (value2 !== void 0)
      return value2;
    var _a2 = tokens[i], nextType = _a2.type, index = _a2.index;
    throw new TypeError("Unexpected ".concat(nextType, " at ").concat(index, ", expected ").concat(type));
  }, "mustConsume");
  var consumeText = /* @__PURE__ */ __name(function() {
    var result2 = "";
    var value2;
    while (value2 = tryConsume("CHAR") || tryConsume("ESCAPED_CHAR")) {
      result2 += value2;
    }
    return result2;
  }, "consumeText");
  var isSafe = /* @__PURE__ */ __name(function(value2) {
    for (var _i = 0, delimiter_1 = delimiter; _i < delimiter_1.length; _i++) {
      var char2 = delimiter_1[_i];
      if (value2.indexOf(char2) > -1)
        return true;
    }
    return false;
  }, "isSafe");
  var safePattern = /* @__PURE__ */ __name(function(prefix2) {
    var prev = result[result.length - 1];
    var prevText = prefix2 || (prev && typeof prev === "string" ? prev : "");
    if (prev && !prevText) {
      throw new TypeError('Must have text between two parameters, missing text after "'.concat(prev.name, '"'));
    }
    if (!prevText || isSafe(prevText))
      return "[^".concat(escapeString(delimiter), "]+?");
    return "(?:(?!".concat(escapeString(prevText), ")[^").concat(escapeString(delimiter), "])+?");
  }, "safePattern");
  while (i < tokens.length) {
    var char = tryConsume("CHAR");
    var name = tryConsume("NAME");
    var pattern = tryConsume("PATTERN");
    if (name || pattern) {
      var prefix = char || "";
      if (prefixes.indexOf(prefix) === -1) {
        path += prefix;
        prefix = "";
      }
      if (path) {
        result.push(path);
        path = "";
      }
      result.push({
        name: name || key++,
        prefix,
        suffix: "",
        pattern: pattern || safePattern(prefix),
        modifier: tryConsume("MODIFIER") || ""
      });
      continue;
    }
    var value = char || tryConsume("ESCAPED_CHAR");
    if (value) {
      path += value;
      continue;
    }
    if (path) {
      result.push(path);
      path = "";
    }
    var open = tryConsume("OPEN");
    if (open) {
      var prefix = consumeText();
      var name_1 = tryConsume("NAME") || "";
      var pattern_1 = tryConsume("PATTERN") || "";
      var suffix = consumeText();
      mustConsume("CLOSE");
      result.push({
        name: name_1 || (pattern_1 ? key++ : ""),
        pattern: name_1 && !pattern_1 ? safePattern(prefix) : pattern_1,
        prefix,
        suffix,
        modifier: tryConsume("MODIFIER") || ""
      });
      continue;
    }
    mustConsume("END");
  }
  return result;
}
__name(parse, "parse");
function match(str, options) {
  var keys = [];
  var re = pathToRegexp(str, keys, options);
  return regexpToFunction(re, keys, options);
}
__name(match, "match");
function regexpToFunction(re, keys, options) {
  if (options === void 0) {
    options = {};
  }
  var _a = options.decode, decode = _a === void 0 ? function(x) {
    return x;
  } : _a;
  return function(pathname) {
    var m = re.exec(pathname);
    if (!m)
      return false;
    var path = m[0], index = m.index;
    var params = /* @__PURE__ */ Object.create(null);
    var _loop_1 = /* @__PURE__ */ __name(function(i2) {
      if (m[i2] === void 0)
        return "continue";
      var key = keys[i2 - 1];
      if (key.modifier === "*" || key.modifier === "+") {
        params[key.name] = m[i2].split(key.prefix + key.suffix).map(function(value) {
          return decode(value, key);
        });
      } else {
        params[key.name] = decode(m[i2], key);
      }
    }, "_loop_1");
    for (var i = 1; i < m.length; i++) {
      _loop_1(i);
    }
    return { path, index, params };
  };
}
__name(regexpToFunction, "regexpToFunction");
function escapeString(str) {
  return str.replace(/([.+*?=^!:${}()[\]|/\\])/g, "\\$1");
}
__name(escapeString, "escapeString");
function flags(options) {
  return options && options.sensitive ? "" : "i";
}
__name(flags, "flags");
function regexpToRegexp(path, keys) {
  if (!keys)
    return path;
  var groupsRegex = /\((?:\?<(.*?)>)?(?!\?)/g;
  var index = 0;
  var execResult = groupsRegex.exec(path.source);
  while (execResult) {
    keys.push({
      // Use parenthesized substring match if available, index otherwise
      name: execResult[1] || index++,
      prefix: "",
      suffix: "",
      modifier: "",
      pattern: ""
    });
    execResult = groupsRegex.exec(path.source);
  }
  return path;
}
__name(regexpToRegexp, "regexpToRegexp");
function arrayToRegexp(paths, keys, options) {
  var parts = paths.map(function(path) {
    return pathToRegexp(path, keys, options).source;
  });
  return new RegExp("(?:".concat(parts.join("|"), ")"), flags(options));
}
__name(arrayToRegexp, "arrayToRegexp");
function stringToRegexp(path, keys, options) {
  return tokensToRegexp(parse(path, options), keys, options);
}
__name(stringToRegexp, "stringToRegexp");
function tokensToRegexp(tokens, keys, options) {
  if (options === void 0) {
    options = {};
  }
  var _a = options.strict, strict = _a === void 0 ? false : _a, _b = options.start, start = _b === void 0 ? true : _b, _c = options.end, end = _c === void 0 ? true : _c, _d = options.encode, encode = _d === void 0 ? function(x) {
    return x;
  } : _d, _e = options.delimiter, delimiter = _e === void 0 ? "/#?" : _e, _f = options.endsWith, endsWith = _f === void 0 ? "" : _f;
  var endsWithRe = "[".concat(escapeString(endsWith), "]|$");
  var delimiterRe = "[".concat(escapeString(delimiter), "]");
  var route = start ? "^" : "";
  for (var _i = 0, tokens_1 = tokens; _i < tokens_1.length; _i++) {
    var token = tokens_1[_i];
    if (typeof token === "string") {
      route += escapeString(encode(token));
    } else {
      var prefix = escapeString(encode(token.prefix));
      var suffix = escapeString(encode(token.suffix));
      if (token.pattern) {
        if (keys)
          keys.push(token);
        if (prefix || suffix) {
          if (token.modifier === "+" || token.modifier === "*") {
            var mod = token.modifier === "*" ? "?" : "";
            route += "(?:".concat(prefix, "((?:").concat(token.pattern, ")(?:").concat(suffix).concat(prefix, "(?:").concat(token.pattern, "))*)").concat(suffix, ")").concat(mod);
          } else {
            route += "(?:".concat(prefix, "(").concat(token.pattern, ")").concat(suffix, ")").concat(token.modifier);
          }
        } else {
          if (token.modifier === "+" || token.modifier === "*") {
            throw new TypeError('Can not repeat "'.concat(token.name, '" without a prefix and suffix'));
          }
          route += "(".concat(token.pattern, ")").concat(token.modifier);
        }
      } else {
        route += "(?:".concat(prefix).concat(suffix, ")").concat(token.modifier);
      }
    }
  }
  if (end) {
    if (!strict)
      route += "".concat(delimiterRe, "?");
    route += !options.endsWith ? "$" : "(?=".concat(endsWithRe, ")");
  } else {
    var endToken = tokens[tokens.length - 1];
    var isEndDelimited = typeof endToken === "string" ? delimiterRe.indexOf(endToken[endToken.length - 1]) > -1 : endToken === void 0;
    if (!strict) {
      route += "(?:".concat(delimiterRe, "(?=").concat(endsWithRe, "))?");
    }
    if (!isEndDelimited) {
      route += "(?=".concat(delimiterRe, "|").concat(endsWithRe, ")");
    }
  }
  return new RegExp(route, flags(options));
}
__name(tokensToRegexp, "tokensToRegexp");
function pathToRegexp(path, keys, options) {
  if (path instanceof RegExp)
    return regexpToRegexp(path, keys);
  if (Array.isArray(path))
    return arrayToRegexp(path, keys, options);
  return stringToRegexp(path, keys, options);
}
__name(pathToRegexp, "pathToRegexp");

// ../../../AppData/Roaming/npm/node_modules/wrangler/templates/pages-template-worker.ts
var escapeRegex = /[.+?^${}()|[\]\\]/g;
function getOriginalPathPrefix(requestPath, normalizedPrefix) {
  let end = 0;
  for (let index = 0; index < normalizedPrefix.length; index++) {
    end++;
    if (normalizedPrefix[index] === "/") {
      while (requestPath[end] === "/") {
        end++;
      }
    }
  }
  return requestPath.slice(0, end);
}
__name(getOriginalPathPrefix, "getOriginalPathPrefix");
function* executeRequest(request) {
  const requestPath = new URL(request.url).pathname;
  const normalizedRequestPath = requestPath.replace(/\/+/g, "/");
  for (const route of [...routes].reverse()) {
    if (route.method && route.method !== request.method) {
      continue;
    }
    const routeMatcher = match(route.routePath.replace(escapeRegex, "\\$&"), {
      end: false
    });
    const mountMatcher = match(route.mountPath.replace(escapeRegex, "\\$&"), {
      end: false
    });
    const matchResult = routeMatcher(requestPath) || routeMatcher(normalizedRequestPath);
    const originalMountMatch = mountMatcher(requestPath);
    const mountMatchResult = originalMountMatch || mountMatcher(normalizedRequestPath);
    if (matchResult && mountMatchResult) {
      const path = originalMountMatch ? originalMountMatch.path : getOriginalPathPrefix(requestPath, mountMatchResult.path);
      for (const handler of route.middlewares.flat()) {
        yield {
          handler,
          params: matchResult.params,
          path
        };
      }
    }
  }
  for (const route of routes) {
    if (route.method && route.method !== request.method) {
      continue;
    }
    const routeMatcher = match(route.routePath.replace(escapeRegex, "\\$&"), {
      end: true
    });
    const mountMatcher = match(route.mountPath.replace(escapeRegex, "\\$&"), {
      end: false
    });
    const matchResult = routeMatcher(requestPath);
    const mountMatchResult = mountMatcher(requestPath);
    if (matchResult && mountMatchResult && route.modules.length) {
      for (const handler of route.modules.flat()) {
        yield {
          handler,
          params: matchResult.params,
          path: matchResult.path
        };
      }
      break;
    }
  }
}
__name(executeRequest, "executeRequest");
var pages_template_worker_default = {
  async fetch(originalRequest, env2, workerContext) {
    let request = originalRequest;
    const handlerIterator = executeRequest(request);
    let data = {};
    let isFailOpen = false;
    const next = /* @__PURE__ */ __name(async (input, init) => {
      if (input !== void 0) {
        let url = input;
        if (typeof input === "string") {
          url = new URL(input, request.url).toString();
        }
        request = new Request(url, init);
      }
      const result = handlerIterator.next();
      if (result.done === false) {
        const { handler, params, path } = result.value;
        const context2 = {
          request: new Request(request.clone()),
          functionPath: path,
          next,
          params,
          get data() {
            return data;
          },
          set data(value) {
            if (typeof value !== "object" || value === null) {
              throw new Error("context.data must be an object");
            }
            data = value;
          },
          env: env2,
          waitUntil: workerContext.waitUntil.bind(workerContext),
          passThroughOnException: /* @__PURE__ */ __name(() => {
            isFailOpen = true;
          }, "passThroughOnException")
        };
        const response = await handler(context2);
        if (!(response instanceof Response)) {
          throw new Error("Your Pages function should return a Response");
        }
        return cloneResponse(response);
      } else if ("ASSETS") {
        const response = await env2["ASSETS"].fetch(request);
        return cloneResponse(response);
      } else {
        const response = await fetch(request);
        return cloneResponse(response);
      }
    }, "next");
    try {
      return await next();
    } catch (error3) {
      if (isFailOpen) {
        const response = await env2["ASSETS"].fetch(request);
        return cloneResponse(response);
      }
      throw error3;
    }
  }
};
var cloneResponse = /* @__PURE__ */ __name((response) => (
  // https://fetch.spec.whatwg.org/#null-body-status
  new Response(
    [101, 204, 205, 304].includes(response.status) ? null : response.body,
    response
  )
), "cloneResponse");
export {
  pages_template_worker_default as default
};
