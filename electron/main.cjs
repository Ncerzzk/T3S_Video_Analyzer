const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const page = path.join(__dirname, 'index.html');
const pageURL = pathToFileURL(page).href;
let window;
let source;
let outputParent;
let resultFolder;
let running = false;

function handle(channel, callback) {
  ipcMain.handle(channel, (event) => {
    if (event.sender !== window.webContents || event.senderFrame?.url !== pageURL) {
      throw new Error('请求来源无效');
    }
    return callback();
  });
}

async function readResults(folder) {
  const manifest = JSON.parse(await fs.readFile(path.join(folder, 'points.json'), 'utf8'));
  if (typeof manifest.source !== 'string' || !Array.isArray(manifest.points) || !manifest.points.length) {
    throw new Error('目录里没有有效的逐球列表');
  }

  const points = await Promise.all(manifest.points.map(async (point) => {
    if (typeof point.clip !== 'string' || !/^\d+_game\d+_point\d+\.mp4$/.test(point.clip)
        || ![point.game, point.point, point.start_sec, point.duration_sec]
          .every((value) => Number.isFinite(Number(value)) && Number(value) >= 0)) {
      throw new Error('逐球列表包含无效的片段记录');
    }
    const clipPath = path.join(folder, point.clip);
    if (!(await fs.stat(clipPath)).isFile()) throw new Error(`片段不存在：${point.clip}`);
    return { ...point, url: pathToFileURL(clipPath).href };
  }));

  resultFolder = folder;
  return { source: manifest.source, folder, points };
}

async function outputFolder() {
  const parent = outputParent || path.dirname(source);
  const name = `${path.parse(source).name}_逐球`;
  for (let suffix = 1; ; suffix++) {
    const destination = path.join(parent, suffix === 1 ? name : `${name} (${suffix})`);
    try {
      await fs.access(destination);
    } catch (error) {
      if (error.code === 'ENOENT') return destination;
      throw error;
    }
  }
}

function splitVideo(destination) {
  const worker = app.isPackaged
    ? path.join(process.resourcesPath, 'worker', 'split_pingpong.exe')
    : process.env.PINGPONG_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const script = app.isPackaged ? [] : [path.join(__dirname, '..', 'split_pingpong.py')];
  const env = { ...process.env, PYTHONIOENCODING: 'utf-8' };
  if (app.isPackaged) env.PINGPONG_FFMPEG_DIR = path.join(process.resourcesPath, 'ffmpeg', 'bin');
  const child = spawn(worker, [...script, source, '--output', destination], {
    env, windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'],
  });
  let pending = '';
  let lastLine = '';
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', (chunk) => {
    const lines = (pending + chunk).split(/\r?\n/);
    pending = lines.pop();
    for (const line of lines) {
      if (line.trim()) {
        lastLine = line.trim();
        if (!window.isDestroyed()) window.webContents.send('cut:progress', lastLine);
      }
    }
  });
  return new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('close', (code) => {
      if (code === 0) resolve();
      else reject(new Error(pending.trim() || lastLine || `切分程序退出（${code}）`));
    });
  });
}

function chooseDirectory(title, defaultPath) {
  return dialog.showOpenDialog(window, {
    title, defaultPath, properties: ['openDirectory', 'createDirectory'],
  });
}

function createWindow() {
  window = new BrowserWindow({
    width: 1220,
    height: 820,
    minWidth: 720,
    minHeight: 600,
    autoHideMenuBar: true,
    backgroundColor: '#111719',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  });
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  window.webContents.on('will-navigate', (event) => event.preventDefault());
  window.loadFile(page);
}

app.whenReady().then(() => {
  handle('cut:choose-input', async () => {
    const selection = await dialog.showOpenDialog(window, {
      title: '选择 T3S 录屏',
      defaultPath: source,
      properties: ['openFile'],
      filters: [{ name: '视频', extensions: ['mp4', 'mov', 'mkv', 'm4v', 'webm'] }],
    });
    if (selection.canceled) return null;
    source = selection.filePaths[0];
    return { source, output: outputParent || path.dirname(source) };
  });
  handle('cut:choose-output', async () => {
    const selection = await chooseDirectory('选择输出位置', outputParent || (source && path.dirname(source)));
    if (selection.canceled) return null;
    [outputParent] = selection.filePaths;
    return outputParent;
  });
  handle('cut:run', async () => {
    if (!source || running) throw new Error('请先选择一个视频');
    running = true;
    try {
      const destination = await outputFolder();
      await splitVideo(destination);
      return await readResults(destination);
    } finally {
      running = false;
      if (window.isDestroyed()) app.quit();
    }
  });
  handle('cut:load', async () => {
    const selection = await chooseDirectory('打开含逐球列表的输出目录', resultFolder);
    if (selection.canceled) return null;
    return readResults(selection.filePaths[0]);
  });
  handle('cut:reveal', () => resultFolder && shell.openPath(resultFolder));
  handle('cut:report', () => resultFolder && shell.openPath(path.join(resultFolder, 'index.html')));
  createWindow();
});

app.on('window-all-closed', () => {
  if (!running) app.quit();
});
