'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

const PAGE_DIR = __dirname
const GREETING = '问一条中文 SRD 5.1 的规则。译文是机器翻译、非官方。'
const REQUIRED_IDS = [
  'messageInput',
  'sendButton',
  'continueButton',
  'messagesContainer',
  'greetingMessage',
  'clearChat',
  'loggedOut',
  'loggedIn',
  'loginStatus',
  'loginEmail',
  'loginCode',
  'accountRole',
  'sendCodeButton',
  'verifyCodeButton',
  'logoutButton',
  'githubLogin',
  'toolStatus',
  'attachButton',
]
const REQUIRED_CLASSES = ['chat-history', 'chat-title', 'new-chat-btn']

function readPage(name) {
  return fs.readFileSync(path.join(PAGE_DIR, name), 'utf8')
}

test('chat shell keeps script ids and the greeting sentence', () => {
  const html = readPage('index.html')
  REQUIRED_IDS.forEach(function (id) {
    assert.match(html, new RegExp('id="' + id + '"'))
  })
  REQUIRED_CLASSES.forEach(function (name) {
    assert.match(html, new RegExp('class="[^"]*\\b' + name + '\\b'))
  })
  assert.ok(html.includes(GREETING))
  assert.equal(html.includes('type="file"'), false)
  assert.match(html, /id="toolStatus"[^>]*hidden/)
})

test('login form sits outside the session sidebar', () => {
  const html = readPage('index.html')
  const sidebarStart = html.indexOf('id="sidebar"')
  const sidebarEnd = html.indexOf('id="sidebarBackdrop"')
  const sidebar = html.slice(sidebarStart, sidebarEnd)
  assert.ok(sidebarStart >= 0 && sidebarEnd > sidebarStart)
  assert.equal(sidebar.includes('id="loginEmail"'), false)
  assert.match(html, /<dialog[^>]*id="accountPanel"/)
  assert.match(html, /id="accountButton"/)
})

test('light shell does not follow the system theme', () => {
  const css = readPage('style.css')
  assert.match(css, /color-scheme:\s*light/)
  assert.equal(css.includes('prefers-color-scheme'), false)
  assert.match(css, /--column-width:\s*45rem/)
  assert.match(css, /max-width:\s*768px/)
  assert.match(css, /body\.sidebar-open \.sidebar/)
})

test('sidebar toggle is added without replacing send or history handlers', () => {
  const js = readPage('script.js')
  assert.match(js, /sidebarToggle/)
  assert.match(js, /sendButton\.addEventListener\("click", onPrimaryClick\)/)
  assert.match(js, /attachButton\.disabled/)
  assert.match(js, /chatHistory\.addEventListener\("click", onHistoryClick\)/)
  assert.match(js, /document\.querySelector\("\.new-chat-btn"\)\.addEventListener\("click", startNewChat\)/)
  assert.equal(js.includes('console.log'), false)
  assert.match(js, /event\.target !== accountPanel/)
  assert.match(js, /sidebarClose\.focus\(\)/)
  assert.match(readPage('index.html'), /for="loginEmail"/)
  assert.match(readPage('index.html'), /for="loginCode"/)
})
