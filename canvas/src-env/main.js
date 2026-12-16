// V6-B 桌面环境检测报告页（B2-D D1）：MPA 第二入口，与画布页（src/）完全隔离。
import { createApp } from 'vue'
import './style.css'
import EnvReport from './EnvReport.vue'

createApp(EnvReport).mount('#app')
