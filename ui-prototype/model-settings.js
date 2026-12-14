const modelDefaults = {
 base: 'https://api.deepseek.com/v1', model: 'deepseek-flash', keyEnv: 'DEEPSEEK_API_KEY',
 timeout: 90, context: 500000, output: 100000, tokenField: 'max_tokens',
 thinking: 'none', temperature: null, jsonMode: true
};
const modelForm = el('modelConnectionForm');
let modelProfile = {...modelDefaults};

function renderSharedModelProfile() {
 // Fill the controls from the last server response.
 for (const [name, value] of Object.entries(modelProfile)) {
  const field = modelForm.elements.namedItem(name);
  if (!field) continue;
  if (field.type === 'checkbox') field.checked = value === true;
  else field.value = value ?? '';
 }
}

async function loadSharedWorkbenchSettings() {
 const settings = await creativeRequest('workbench-settings');
 modelProfile = settings.profile;
 agentRequestLimit = settings.maxRequests;
 maxAgentRequests.value = String(agentRequestLimit);
 autoAcceptDrafts.checked = settings.autoAccept;
 renderSharedModelProfile();
}
renderSharedModelProfile();
loadSharedWorkbenchSettings().catch(error => {
 el('modelConnectionStatus').textContent = '读取服务器设置失败：' + error.message;
});

function enteredModelProfile() {
 // Send connection metadata and the credential variable name.
 const values = modelForm.elements;
 const temperature = values.temperature.value;
 return {
  base: values.base.value.trim(), model: values.model.value.trim(), keyEnv: values.keyEnv.value.trim(),
  timeout: Number(values.timeout.value), context: Number(values.context.value), output: Number(values.output.value),
  tokenField: values.tokenField.value, thinking: values.thinking.value,
  temperature: temperature === '' ? null : Number(temperature), jsonMode: values.jsonMode.checked
 };
}

modelForm.onsubmit = async event => {
 event.preventDefault();
 const profile = enteredModelProfile();
 if (profile.output >= profile.context) {
  el('modelConnectionStatus').textContent = '输出上限必须小于上下文窗口。';
  return;
 }
 if (profile.keyEnv && !/^[A-Z][A-Z0-9_]*_API_KEY$/.test(profile.keyEnv)) {
  el('modelConnectionStatus').textContent = '请填写密钥变量名，例如 DEEPSEEK_API_KEY。';
  return;
 }
 try {
  const saved = await creativeRequest('workbench-settings', {profile});
  modelProfile = saved.profile;
  renderSharedModelProfile();
  el('modelConnectionStatus').textContent = '模型配置已保存到服务器。';
 } catch (error) {
  el('modelConnectionStatus').textContent = error.message;
 }
};

el('checkModelConnection').onclick = async () => {
 if (!modelForm.reportValidity()) return;
 const button = el('checkModelConnection');
 const status = el('modelConnectionStatus');
 if (location.protocol === 'file:') {
  status.textContent = '请通过本地工作台地址检查连接。';
  return;
 }
 button.disabled = true;
 status.textContent = '正在检查模型列表…';
 try {
  const result = await creativeRequest('models/check', {profile: enteredModelProfile()});
  status.textContent = '模型可用：' + result.model;
 } catch (error) {
  status.textContent = error.message;
 } finally {
  button.disabled = false;
 }
};
