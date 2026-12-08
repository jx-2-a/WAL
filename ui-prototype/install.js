const installWorkspace = document.getElementById('installWorkspace');
const installWorkspaceStatus = document.getElementById('installWorkspaceStatus');
const downloadWorkspaceApk = document.getElementById('downloadWorkspaceApk');
let workspaceInstallPrompt = null;
const workspaceIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
 (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const workspaceAndroid = /Android/.test(navigator.userAgent);

function renderWorkspaceInstall() {
 // Show the native installation button only when the browser supplies a prompt.
 const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
 installWorkspace.hidden = standalone || !workspaceInstallPrompt;
 installWorkspaceStatus.textContent = standalone ? '当前已在应用窗口中打开。'
  : workspaceInstallPrompt ? '安装后可从设备桌面打开叙间。'
  : workspaceIOS ? '在 Safari 的分享菜单选「添加到主屏幕」，打开「作为网页 App 打开」。'
  : workspaceAndroid ? '在 Chrome 菜单选「安装应用」或「添加到主屏幕」。'
  : '请用启动脚本的 -Install 模式打开 Edge，再从 Edge 菜单安装此应用。';
}

window.addEventListener('beforeinstallprompt', event => {
 event.preventDefault();
 workspaceInstallPrompt = event;
 renderWorkspaceInstall();
});

installWorkspace.onclick = async () => {
 // Each native installation prompt can be used once.
 const prompt = workspaceInstallPrompt;
 if (!prompt) return;
 workspaceInstallPrompt = null;
 installWorkspace.disabled = true;
 try {
  await prompt.prompt();
  const choice = await prompt.userChoice;
  renderWorkspaceInstall();
  if (choice.outcome === 'accepted') installWorkspaceStatus.textContent = '已提交安装，可从设备桌面打开。';
 } catch {
  renderWorkspaceInstall();
 } finally {
  installWorkspace.disabled = false;
 }
};

window.addEventListener('appinstalled', () => {
 workspaceInstallPrompt = null;
 renderWorkspaceInstall();
 installWorkspaceStatus.textContent = '叙间已安装，可从设备桌面打开。';
});
document.querySelector('[data-settings="workspaceInstallPanel"]').addEventListener('click', async () => {
 // Show the download only on deployments that supply an APK.
 try {
  const response = await fetch(downloadWorkspaceApk.href);
  downloadWorkspaceApk.hidden = !response.ok ||
   response.headers.get('Content-Type') !== 'application/vnd.android.package-archive';
  await response.body?.cancel();
 } catch {
  downloadWorkspaceApk.hidden = true;
 }
});
renderWorkspaceInstall();
