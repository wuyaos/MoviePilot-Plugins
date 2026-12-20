<script setup>
import { ref, reactive, computed, inject, onMounted, onBeforeUnmount } from 'vue'
import { watchHostTheme } from './theme.js'
const props = defineProps({ api: Object, pluginId: {type:String,default:'AutoPtCheckin'}, show_switch: {type:Boolean,default:true} })
const brokenIcons = ref({})
// 规范 5.8：复用宿主统一 Toast；注入不存在时静默降级，保留页面内状态提示。
const toast = inject('moviepilot:toast', null)
const emit = defineEmits(['close','switch','layout','action'])
const stats = ref(null), history = ref({total:0,items:[]}), error = ref('')
const showAllSites = ref(false), dayOverrides = ref({})
const siteFilter = ref('')
function toggleSiteFilter(key) { siteFilter.value = siteFilter.value === key ? '' : key; showAllSites.value = false }
const siteLimit = 8
// 统一结果值（signed/login_ok/failed/pending/skipped/cancelled）+ reason 精确值；
// 旧记录/旧载荷无 reason 字段，按旧原始 status 兼容推导，不重写。
const LEGACY_REASONS = {unconfirmed: 'result_unknown', network_error: 'network_error',
  maintenance: 'maintenance', protocol_pending: 'protocol_pending', auth_failed: 'auth_failed'}
const legacyReason = status => LEGACY_REASONS[status] || ''
const trackReason = (site, kind) => site[kind + '_reason'] || legacyReason(site[kind + '_status'])
const trackVerdict = (site, kind) => {
  // 已暂停、未启用、结构不支持的轨道不参与排序：否则「只签到不登录」的站点会被永久顶到最前
  if (site.site_paused || !site[kind + '_selected']) return null
  if (site[kind + '_state'] === 'disabled') return null
  return site[kind + '_state'] === 'success'
}
const trackPriority = site => [trackVerdict(site, 'sign'), trackVerdict(site, 'login')]
  .some(verdict => verdict === false) ? 1 : 0
const sortedSites = computed(() => [...(stats.value?.sites || [])].sort((a, b) => trackPriority(b) - trackPriority(a)))
function trackMatches(site, filter) {
  const track = kind => ({state: site[kind + '_state'], status: site[kind + '_status'], reason: trackReason(site, kind)})
  const unknown = t => (t.state === 'failed' && t.status === 'unconfirmed') ||
    (t.state === 'pending' && t.reason === 'result_unknown')
  const failed = t => t.state === 'failed' && !unknown(t)
  const pending = t => t.state === 'pending' || t.state === 'disabled'
  const s = track('sign'), l = track('login')
  return ({sign_success: s.state === 'success', sign_failed: failed(s),
           sign_unknown: unknown(s), sign_pending: pending(s),
           login_success: l.state === 'success', login_failed: failed(l),
           login_unknown: unknown(l), login_pending: pending(l),
           paused: !!site.site_paused})[filter]
}
const filterCounts = computed(() => {
  const list = stats.value?.sites || []
  const counts = {}
  for (const item of trackStates) counts[item.key] = list.filter(site => trackMatches(site, item.key)).length
  return counts
})
const filteredSites = computed(() => sortedSites.value.filter(site => !siteFilter.value || trackMatches(site, siteFilter.value)))
const visibleSites = computed(() => showAllSites.value ? filteredSites.value : filteredSites.value.slice(0, siteLimit))
function formatTime(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const pad = number => String(number).padStart(2, '0')
  return `${date.getFullYear()}/${pad(date.getMonth()+1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}
function historyDay(value) {
  if (!value || Number.isNaN(new Date(value).getTime())) return '日期未知'
  return formatTime(value).slice(0, 10).replaceAll('/', '-')
}
const SUCCESS_STATUSES = new Set(['success', 'signed', 'already', 'login_ok'])
const UNREACHABLE_REASONS = new Set(['network_error', 'maintenance', 'protocol_pending'])
const historyDays = computed(() => {
  const groups = new Map()
  const bucket = () => ({total: 0, success: 0, failed: 0, unconfirmed: 0, unreachable: 0})
  history.value.items.forEach((item, index) => {
    const day = historyDay(item.time)
    if (!groups.has(day)) groups.set(day, {day, records: [], sign: bucket(), login: bucket()})
    const group = groups.get(day)
    group.records.push({item, index})
    const track = item.action === 'login' ? group.login : group.sign
    track.total++
    const reason = item.reason || legacyReason(item.status)
    if (SUCCESS_STATUSES.has(item.status)) track.success++
    else if (item.status === 'failed' || item.status === 'auth_failed') track.failed++
    else if (item.status === 'pending' || item.status === 'unconfirmed') {
      if (UNREACHABLE_REASONS.has(reason)) track.unreachable++
      else track.unconfirmed++
    }
  })
  return [...groups.values()].sort((a, b) => b.day.localeCompare(a.day))
})
function dayIsOpen(day) {
  if (day in dayOverrides.value) return !!dayOverrides.value[day]
  return historyDays.value.length > 0 && historyDays.value[0].day === day
}
function toggleDay(day) { dayOverrides.value[day] = !dayIsOpen(day) }
const REASON_LABELS = {already_signed: '已签', result_unknown: '结果待确认', network_error: '不可达',
  maintenance: '维护中', protocol_pending: '待验证', auth_failed: '认证失败'}
const trackChip = (site, kind) => {
  const state = site[kind + '_state']
  const status = site[kind + '_status']
  const reason = trackReason(site, kind)
  const label = kind === 'login' ? '登录' : '签到'
  if (state === 'success') return [label, 'success']
  if (state === 'failed') return [label, (status === 'unconfirmed' || reason === 'result_unknown') ? 'unknown' : 'failure']
  if (state === 'pending') return [label, reason === 'result_unknown' ? 'unknown' : 'off']
  return [label, 'off']
}
function trackTitle(site, kind) {
  const message = site[kind + '_message']
  if (message) return message
  const state = site[kind + '_state']
  const reason = trackReason(site, kind)
  if (state === 'pending') return REASON_LABELS[reason] || '待执行'
  return '未进行'
}
const cardCls = site => {
  const pick = (state, raw, reason) =>
    state === 'success' ? 'success'
      : state === 'failed' ? ((raw === 'unconfirmed' || reason === 'result_unknown') ? 'unknown' : 'failure')
      : (state === 'pending' && reason === 'result_unknown') ? 'unknown' : ''
  return pick(site.sign_state, site.sign_status, trackReason(site, 'sign')) ||
    pick(site.login_state, site.login_status, trackReason(site, 'login')) || 'off'
}
function cardMessage(site) {
  const pick = (kind) => {
    const label = kind === 'login' ? '登录' : '签到'
    const msg = site[kind + '_message']
    if (site[kind + '_state'] === 'success') return msg ? `${label}：${msg}` : `${label}：成功`
    return msg ? `${label}：${msg}` : ''
  }
  return pick('sign') || pick('login')
}
const trackStates = [
  {key: 'sign_success', label: '签到成功', cls: 'success'},
  {key: 'sign_failed', label: '签到失败', cls: 'failure'},
  {key: 'sign_unknown', label: '签到待确认', cls: 'unknown'},
  {key: 'sign_pending', label: '签到待执行', cls: 'off'},
  {key: 'login_success', label: '登录成功', cls: 'success'},
  {key: 'login_failed', label: '登录失败', cls: 'failure'},
  {key: 'login_unknown', label: '登录待确认', cls: 'unknown'},
  {key: 'login_pending', label: '登录待执行', cls: 'off'},
  {key: 'paused', label: '已暂停', cls: 'off'},
]
const states = {success:['成功','success'],signed:['已签','signed'],login_ok:['登录成功','signed'],failed:['失败','failure'],pending:['待处理','off'],skipped:['已跳过','off'],cancelled:['已取消','off'],unconfirmed:['结果待确认','unknown'],maintenance:['维护中','off'],network_error:['不可达','off'],protocol_pending:['待验证','off'],auth_failed:['认证失败','failure'],disabled:['停用','off'],off:['未进行','off']}
// 历史行徽标：新统一值按 reason 细分，旧原始值经 legacyReason 兼容推导。
function historyBadge(item) {
  const key = item.status, reason = item.reason || legacyReason(key)
  if (key === 'signed') return reason === 'already_signed' ? states.signed : ['成功','success']
  if (key === 'pending') return ({result_unknown: ['结果待确认','unknown'], network_error: ['不可达','off'],
    maintenance: ['维护中','off'], protocol_pending: ['待验证','off']})[reason] || ['待执行','off']
  return states[key] || ['结果待确认','unknown']
}
function formatShort(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const pad = number => String(number).padStart(2, '0')
  return `${date.getFullYear()}/${pad(date.getMonth()+1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}
const timeWindow = computed(() => { const pad = n => String(n ?? 0).padStart(2, '0'); return `${pad(stats.value?.schedule?.begin_hour)}:00~${pad(stats.value?.schedule?.end_hour)}:00` })
function siteName(id) {
  const s = (stats.value?.sites || []).find(x => x.id === id || String(x.id) === String(id))
  return s ? s.name : id
}
function resultMessage(item) { return [item.message, item.reward].filter(Boolean).join(' ') }
async function get(path) { const response = await props.api.get(`plugin/${props.pluginId}/${path}`); if (response?.success === false) throw new Error(response.message); return response?.data ?? response }
const refreshing = ref(false), runningAll = ref(false), cleaning = ref(false)
const busySites = reactive({})
const cleanDialog = ref(null)
let pollTimer = null, pollAttempts = 0
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
  pollAttempts = 0
}
function startRunPolling() {
  stopPolling()
  pollTimer = setInterval(async () => {
    pollAttempts++
    try {
      await fetchData(true)
      const st = await get('status')
      if (!st?.round_active && pollAttempts >= 2) {
        stopPolling()
        runningAll.value = false
      }
    } catch {}
    if (pollAttempts >= 40) {
      stopPolling()
      runningAll.value = false
    }
  }, 3000)
}
async function loadHistory() {
  const first = await get('history?page=1&size=100')
  const items = [...first.items]
  for (let page = 2; items.length < first.total; page++) {
    const next = await get(`history?page=${page}&size=100`)
    if (!next.items.length) break
    items.push(...next.items)
  }
  return {total: first.total, items}
}
async function load() { return fetchData(false) }
async function fetchData(silent = false) {
  if (!silent) refreshing.value = true
  error.value = ''
  try {
    [stats.value, history.value] = await Promise.all([get('stats'), loadHistory()])
    emit('action')
  } catch (e) { error.value = e.message || '加载失败'; toast?.error(error.value) }
  finally { if (!silent) refreshing.value = false }
}
async function toggleSitePaused(site) {
  const id = String(site.id)
  if (busySites[id]) return
  const wasPaused = !!site.site_paused
  busySites[id] = true; error.value = ''
  try {
    const config = await get('config')
    const paused = new Set((config.paused_sites || []).map(String))
    wasPaused ? paused.delete(id) : paused.add(id)
    const response = await props.api.put(`plugin/${props.pluginId}/config`, {...config, paused_sites: [...paused]})
    if (response?.success === false) throw new Error(response.message)
    site.site_paused = !wasPaused
    toast?.success(wasPaused ? `已恢复 ${site.name}` : `已暂停 ${site.name}`)
    await fetchData(true)
  } catch (e) { site.site_paused = wasPaused; error.value = e.message || '站点暂停状态保存失败'; toast?.error(error.value) }
  finally { delete busySites[id] }
}
function confirmCleanToday() {
  cleanDialog.value?.close()
  execute('clean_today')
}
async function execute(action, domain = '') {
  const key = domain ? String(domain) : ''
  if (action === 'run_once') runningAll.value = true
  else if (action === 'clean_today') cleaning.value = true
  else if (key) busySites[key] = true
  error.value = ''
  try {
    const response = await props.api.post(`plugin/${props.pluginId}/${action}${domain ? '?domain='+encodeURIComponent(domain) : ''}`)
    if (response?.success === false) throw new Error(response.message)
    if (action === 'run_once') {
      toast?.info('已在后台开始执行签到轮次')
      await fetchData(true)
      startRunPolling()
      return
    }
    if (action === 'clean_today') toast?.success('已清理今日缓存并重置状态')
    await load()
  } catch (e) {
    error.value = e.message || '执行请求失败'
    toast?.error(error.value)
    if (action === 'run_once') runningAll.value = false
  } finally {
    if (action === 'clean_today') cleaning.value = false
    else if (key) delete busySites[key]
  }
}
let stopTheme
onMounted(() => { stopTheme = watchHostTheme(); load() })
onBeforeUnmount(() => { stopPolling(); stopTheme?.() })
emit('layout',{maxWidth:'1000px'})
</script>
<template><div class="pt-center"><section class="card embedded-card" aria-label="运行数据页"><div class="card-head"><h2>PT 签到中心</h2><div class="row"><button v-if="show_switch" class="btn ghost" @click="emit('switch')">配置</button><button class="btn ghost" @click="emit('close')">关闭</button></div></div>
<div v-if="error" class="alert-banner" role="alert"><span>{{ error }}</span><div class="row" style="gap:8px"><button class="btn ghost mini" @click="load()">重试</button><button class="btn subtle mini" aria-label="关闭错误提示" @click="error = ''">×</button></div></div>
<template v-if="stats"><div class="win"><div class="topline"><div><h3 style="margin:0">站点状态总览</h3><p class="hint">下次调度：<b>{{ formatShort(stats.next_schedule) || '暂无调度' }}</b> · {{ stats.schedule.mode === 'cron' ? 'Cron：' + (stats.schedule.cron || '未配置') : '间隔：' + stats.schedule.interval_hours + ' 小时 · ' + timeWindow }}</p></div><div class="row" style="gap:8px"><button class="btn ghost" :disabled="runningAll" @click="execute('run_once')">{{ runningAll ? '执行中…' : '立即运行' }}</button><button class="btn ghost" :disabled="cleaning" @click="cleanDialog?.showModal()">{{ cleaning ? '清理中…' : '清理缓存' }}</button><button class="btn ghost refresh-btn" aria-label="刷新数据" title="刷新数据" :disabled="refreshing" @click="load()">⟳</button></div></div>
<div class="stats-row"><div class="stat-card" v-for="group in [{key:'sign',label:'签到统计'},{key:'login',label:'登录统计'}]" :key="group.key"><h4 class="stats-title">{{ group.label }}</h4><div class="stats-numbers"><button type="button" class="stat-num-btn num-success" @click="toggleSiteFilter(group.key + '_success')">{{ (stats.latest[group.key]||{}).success || 0 }}</button><span class="stats-sep">/</span><button type="button" class="stat-num-btn num-failure" @click="toggleSiteFilter(group.key + '_failed')">{{ (stats.latest[group.key]||{}).failed || 0 }}</button><span class="stats-sep">/</span><button type="button" class="stat-num-btn num-unknown" @click="toggleSiteFilter(group.key + '_pending')">{{ (stats.latest[group.key]||{}).pending || 0 }}</button></div><div class="stats-labels"><span class="num-success">成功</span><span class="stats-sep">/</span><span class="num-failure">失败</span><span class="stats-sep">/</span><span class="num-unknown">待处理</span></div></div></div>
<div class="site-filters" aria-label="筛选站点状态"><button v-for="item in trackStates" :key="item.key" type="button" class="chip" :class="[item.cls, !filterCounts[item.key] && siteFilter !== item.key ? 'is-zero' : '']" :aria-pressed="siteFilter === item.key" @click="toggleSiteFilter(item.key)">{{ item.label }}<span class="filter-count">{{ filterCounts[item.key] || 0 }}</span></button></div>
<div class="data-grid-wrap"><div class="data-grid"><article v-for="site in visibleSites" :key="site.id" class="site-card" :class="['is-'+cardCls(site), site.site_paused ? 'is-paused' : '']">
<div class="site-r1"><button type="button" class="pwr" :class="site.site_paused ? 'paused' : 'active'" :disabled="!!busySites[String(site.id)]" :aria-pressed="!!site.site_paused" :aria-label="site.site_paused ? '恢复站点' : '暂停站点'" @click="toggleSitePaused(site)">⏻</button><strong class="site-label"><img v-if="site.icon && !brokenIcons[site.id]" class="site-icon" :src="site.icon" alt="" @error="brokenIcons[site.id] = true"><span v-else class="site-icon site-initial" aria-hidden="true">{{ site.name?.slice(0,1) }}</span><a v-if="site.url" class="site-link" :href="site.url" target="_blank" rel="noopener" @click.stop>{{ site.name }}</a><span v-else>{{ site.name }}</span></strong><span class="head-right"><button v-if="site.sign_selected && !site.sign_disabled_struct && trackChip(site,'sign')" type="button" class="chip" :class="trackChip(site,'sign')[1]" :title="site.site_paused ? '站点已暂停执行' : trackTitle(site,'sign')" :disabled="site.site_paused || !!busySites[String(site.id)]" @click="execute('signin_by_domain',site.id)">{{ trackChip(site,'sign')[0] }}</button><button v-if="site.login_selected && !site.login_disabled_struct && trackChip(site,'login')" type="button" class="chip" :class="trackChip(site,'login')[1]" :title="site.site_paused ? '站点已暂停执行' : trackTitle(site,'login')" :disabled="site.site_paused || !!busySites[String(site.id)]" @click="execute('login_by_domain',site.id)">{{ trackChip(site,'login')[0] }}</button></span></div>
<div class="site-caps"><span v-if="site.cloudsign_selected" class="chip badge-shield-cloud">云签</span><span v-if="site.emulate" class="chip badge-emulate">仿真</span><span v-if="site.proxy" class="chip blue">代理</span><span v-if="site.notice" class="chip badge-notice" :title="site.notice">{{ site.notice }}</span></div>
<p class="site-msg" :title="cardMessage(site)">{{ cardMessage(site) }}</p></article></div></div><button v-if="filteredSites.length > siteLimit" class="btn ghost sites-toggle" :aria-expanded="showAllSites" @click="showAllSites = !showAllSites">{{ showAllSites ? '收起其余站点' : `展开其余 ${filteredSites.length - siteLimit} 个站点` }}</button><div v-if="!stats.sites.length" class="empty">暂无站点结果</div><div v-else-if="!filteredSites.length" class="empty">该状态暂无站点</div><h3 style="margin:28px 0 0">历史记录</h3></div>
<div class="table-wrap"><table><caption class="hint" style="text-align:left;padding:0 24px 12px">{{ history.total || 0 }} 条记录</caption><thead><tr><th v-for="label in ['时间','站点','状态','最近消息']" :key="label" scope="col">{{ label }}</th></tr></thead><tbody><template v-for="group in historyDays" :key="group.day"><tr class="history-day"><th colspan="4"><button class="btn ghost mini" :aria-expanded="dayIsOpen(group.day)" @click="toggleDay(group.day)">{{ dayIsOpen(group.day) ? '▾' : '▸' }} {{ group.day }} · 签到 {{ group.sign.total }}：成功 {{ group.sign.success }} / 失败 {{ group.sign.failed }} / 未确认 {{ group.sign.unconfirmed }} / 不可达 {{ group.sign.unreachable }}<template v-if="group.login.total"> · 登录 {{ group.login.total }}：成功 {{ group.login.success }} / 失败 {{ group.login.failed }} / 未确认 {{ group.login.unconfirmed }} / 不可达 {{ group.login.unreachable }}</template></button></th></tr><template v-if="dayIsOpen(group.day)"><template v-for="{item,index} in group.records" :key="index"><tr><td>{{ formatTime(item.time) }}</td><td>{{ siteName(item.site) }}</td><td><span class="chip" :class="historyBadge(item)[1]">{{ historyBadge(item)[0] }}</span></td><td>{{ resultMessage(item) }}</td></tr></template></template></template><tr v-if="!historyDays.length"><td colspan="4" class="muted">暂无历史记录</td></tr></tbody></table></div></template><div v-else-if="!error" class="win">加载中…</div>
<dialog ref="cleanDialog" class="confirm-dialog" aria-labelledby="clean-dialog-title"><div class="card-head"><h3 id="clean-dialog-title">确认清理今日缓存？</h3></div><div class="confirm-body"><p class="hint" style="margin:0">将清空今日已记录的签到与登录状态，所有启用站点会重新进入待执行队列。</p></div><div class="footer"><button type="button" class="btn subtle" autofocus @click="cleanDialog?.close()">取消</button><button type="button" class="btn danger" @click="confirmCleanToday">确认清理</button></div></dialog>
</section></div></template>
<style scoped src="./preview.css"></style>
<style scoped> .site-card .head-right .chip{min-height:24px;padding:0 8px;line-height:24px;border-radius:12px;gap:3px}.site-card .chip:disabled{opacity:.6;cursor:not-allowed} </style>
