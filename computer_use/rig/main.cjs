/** Test-only Electron main. Drives the native helper on a real desktop without the production UI. */
const {app, powerMonitor} = require('electron');
const {execFileSync} = require('node:child_process');
const {createInterface} = require('node:readline');
const {join} = require('node:path');
const {ComputerTransport} = require('../../desktop/dist/computer-transport.js');
const {ComputerController} = require('../../desktop/dist/computer-controller.js');
const {ComputerHelper} = require('../../desktop/dist/computer-helper.js');
const {fixturePolicy} = require('./policy.cjs');

app.setActivationPolicy('prohibited');

function write(frame) {
  return new Promise((resolve, reject) => {
    process.stdout.write(JSON.stringify(frame) + '\n', error => error ? reject(error) : resolve());
  });
}

async function run() {
  await app.whenReady();
  const lines = createInterface({input: process.stdin, terminal: false})[Symbol.asyncIterator]();
  const settings = JSON.parse((await lines.next()).value);
  const bundle = join(settings.directory, 'Pulsara Fixture.app');
  execFileSync('/usr/bin/codesign', ['--verify', '--strict', '-R=identifier "dev.pulsara.fixture"', bundle]);
  function record(event) {
    process.stdout.write(JSON.stringify({type:'rig-event', event}) + '\n');
  }
  const policy = fixturePolicy(settings, record);
  const helper = new ComputerHelper(join(__dirname, '../../desktop/resources'), false);
  const device = new ComputerController(helper, {
    render() {},
    locked() {
      const idle = powerMonitor.getSystemIdleState(1);
      return idle === 'unknown' ? null : idle === 'locked';
    },
    handoff({sessionId}) {
      record({kind:'handoff', sessionId});
      return true;
    },
    stop(sessionId, reason) {
      record({kind:'stop', sessionId, reason});
      transport.stop(sessionId, reason);
    },
  });
  const transport = new ComputerTransport({
    humanTurnStarted: sessionId => device.humanTurnStarted(sessionId),
    desktopIdle: sessionId => device.desktopIdle(sessionId),
    request: (request, signal) => policy.request(device, request, signal),
    disconnect: () => device.disconnect(),
  }, write, () => process.stdin.destroy(new Error('Computer transport failed')));
  try {
    device.connect();
    process.stdout.write('ready\n');
    for await (const line of lines) transport.accept(JSON.parse(line));
  } finally {
    await transport.close();
  }
}

run().then(() => app.exit(0), error => {
  console.error(error);
  app.exit(1);
});
