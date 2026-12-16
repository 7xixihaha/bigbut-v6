<script setup>
import { onMounted, ref } from 'vue'

const emit = defineEmits(['done'])
const mode = ref('cloud')
const username = ref('')
const password = ref('')
const loading = ref(false)
const checking = ref(true)
const error = ref('')
const loggedUser = ref(null)

async function post(path, body) {
  const res = await fetch(path, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok || !data.ok) throw new Error(data.message || data.error || ('HTTP ' + res.status))
  return data
}

async function checkSession() {
  try {
    const res = await fetch('/api/desktop/cloud/session', { credentials: 'same-origin' })
    const data = await res.json().catch(() => ({}))
    if (data.logged_in) {
      loggedUser.value = data
      mode.value = 'cloud'
    }
  } catch (e) {}
  checking.value = false
}

async function doLogin() {
  error.value = ''
  if (!username.value.trim() || !password.value) {
    error.value = '请输入账号和密码'
    return
  }
  loading.value = true
  try {
    const data = await post('/api/desktop/cloud/login', {
      username: username.value.trim(), password: password.value,
    })
    loggedUser.value = data
    localStorage.setItem('v6b-usage-mode', 'cloud')
    window.dispatchEvent(new CustomEvent('v6b-mode-change', { detail: 'cloud' }))
    emit('done')
  } catch (e) {
    error.value = e.message || '登录失败'
  } finally {
    loading.value = false
  }
}

function useLocal() {
  localStorage.setItem('v6b-usage-mode', 'local')
  window.dispatchEvent(new CustomEvent('v6b-mode-change', { detail: 'local' }))
  emit('done')
}

function enterLoggedIn() {
  localStorage.setItem('v6b-usage-mode', 'cloud')
  window.dispatchEvent(new CustomEvent('v6b-mode-change', { detail: 'cloud' }))
  emit('done')
}

onMounted(checkSession)
</script>

<template>
  <div class="gate">
    <div class="gate-card">
      <div class="gate-brand"><span class="dot"></span>V6-B 桌面</div>
      <h1>选择使用方式</h1>
      <p class="sub">云模式使用我们的云端模型与积分；单机模式使用本机 ComfyUI。</p>

      <div class="mode-tabs">
        <button :class="{ active: mode === 'cloud' }" @click="mode = 'cloud'">云模式</button>
        <button :class="{ active: mode === 'local' }" @click="mode = 'local'">单机模式</button>
      </div>

      <div v-if="mode === 'cloud'" class="pane">
        <template v-if="loggedUser">
          <div class="ok-line">已登录：{{ loggedUser.username }}</div>
          <div class="hint">余额：{{ loggedUser.balance ?? '—' }} 积分</div>
          <button class="primary big" @click="enterLoggedIn">进入云模式</button>
        </template>
        <template v-else>
          <label>账号</label>
          <input v-model="username" autocomplete="username" placeholder="V6 用户名" @keydown.enter="doLogin">
          <label>密码</label>
          <input v-model="password" type="password" autocomplete="current-password"
                 placeholder="V6 密码" @keydown.enter="doLogin">
          <div v-if="error" class="err">{{ error }}</div>
          <button class="primary big" :disabled="loading || checking" @click="doLogin">
            {{ loading ? '登录中…' : '登录云模式' }}
          </button>
          <div class="hint">登录后使用云端模型；本机不需要 ComfyUI。</div>
        </template>
      </div>

      <div v-else class="pane">
        <div class="hint">单机模式会使用本机 GPU / ComfyUI；首次启动需要下载本地运行环境。</div>
        <button class="ghost big" @click="useLocal">直接进入单机模式</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.gate {
  position: fixed; inset: 40px 0 0 0; z-index: 500;
  background: radial-gradient(60% 60% at 50% 35%, rgba(43,74,203,.18), transparent 70%), #0B0F1A;
  display: grid; place-items: center; color: #E8EDF8;
  font-family: Inter, "PingFang SC", "Noto Sans SC", system-ui, sans-serif;
}
.gate-card { width: min(420px, 90vw); padding: 26px 28px 24px; border-radius: 16px;
  background: #121927; border: 1px solid #263247; box-shadow: 0 24px 70px rgba(0,0,0,.45); }
.gate-brand { display: flex; align-items: center; gap: 8px; color: #7E8AA0;
  font-size: 11px; font-weight: 700; letter-spacing: .08em; }
.dot { width: 8px; height: 8px; border-radius: 3px; background: linear-gradient(135deg,#2B4ACB,#7ee2a8); }
h1 { font-size: 22px; margin: 12px 0 6px; letter-spacing: -.02em; }
.sub { font-size: 12.5px; color: #93A0B8; line-height: 1.7; margin: 0 0 18px; }
.mode-tabs { display: flex; gap: 6px; margin-bottom: 16px; }
.mode-tabs button { flex: 1; height: 34px; border-radius: 9px; border: 1px solid #263247;
  background: #0F1622; color: #93A0B8; font-size: 12.5px; cursor: pointer; }
.mode-tabs button.active { border-color: #2B4ACB; background: rgba(43,74,203,.18); color: #fff; }
.pane { display: flex; flex-direction: column; gap: 8px; }
label { font-size: 11.5px; color: #93A0B8; margin-top: 4px; }
input { height: 40px; border-radius: 9px; border: 1px solid #263247; background: #0B111C;
  color: #E8EDF8; padding: 0 12px; font-size: 13px; outline: none; }
input:focus { border-color: #2B4ACB; }
button.primary { border: 0; border-radius: 9px; background: #2B4ACB; color: #fff;
  font-size: 13px; font-weight: 600; cursor: pointer; }
button.primary:hover { background: #3457E0; }
button.ghost { border: 1px solid #263247; border-radius: 9px; background: transparent;
  color: #C6D0E0; font-size: 13px; cursor: pointer; }
button.big { height: 42px; margin-top: 6px; }
button:disabled { opacity: .6; cursor: default; }
.hint { font-size: 11px; color: #7E8AA0; line-height: 1.6; }
.err { font-size: 11.5px; color: #ff7b72; }
.ok-line { font-size: 14px; font-weight: 700; color: #7ee2a8; margin-top: 8px; }
</style>
