const modelSettingsKey = 'wal.ui-prototype.model-connection.v1';
const modelDefaults = {
 base: 'https://api.deepseek.com/v1', model: 'deepseek-flash', keyEnv: 'DEEPSEEK_API_KEY',
 timeout: 90, context: 32768, output: 1024, tokenField: 'max_tokens',
 thinking: 'none', temperature: null, jsonMode: true
};
const modelForm = el('modelConnectionForm');
let modelProfile = {...modelDefaults};

try {
 const saved = JSON.parse(localStorage.getItem(modelSettingsKey));
 if (saved && typeof saved === 'object') modelProfile = {...modelDefaults, ...saved};
} catch {
 el('modelConnectionStatus').textContent = '无法读取模型配置，已载入默认值。';
}
for (const [name, value] of Object.entries(modelProfile)) {
 const field = modelForm.elements.namedItem(name);
 if (!field) continue;
 if (field.type === 'checkbox') field.checked = value === true;
 else field.value = value ?? '';
}

function enteredModelProfile() {
 // Only connection metadata is persisted in the browser.
 const values = modelForm.elements;
 const temperature = values.temperature.value;
 return {
  base: values.base.value.trim(), model: values.model.value.trim(), keyEnv: values.keyEnv.value.trim(),
  timeout: Number(values.timeout.value), context: Number(values.context.value), output: Number(values.output.value),
  tokenField: values.tokenField.value, thinking: values.thinking.value,
  temperature: temperature === '' ? null : Number(temperature), jsonMode: values.jsonMode.checked
 };
}

modelForm.onsubmit = event => {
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
 modelProfile = profile;
 try {
  localStorage.setItem(modelSettingsKey, JSON.stringify(profile));
  el('modelConnectionStatus').textContent = '模型配置已保存。';
 } catch {
  el('modelConnectionStatus').textContent = '配置已应用，无法保存到当前浏览器。';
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
