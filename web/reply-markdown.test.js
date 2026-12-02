'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

const PAGE_DIR = __dirname
const LINK_URL = 'https://example.com/rules/fireball'
const PAGE_TEXT = '见 [规则](' + LINK_URL + ')'
const SCRIPT_TEXT = '<script>alert(1)</script>'
const JS_LINK = '[点我](javascript:alert(1))'
const USER_MARKDOWN = '**不是链接** [规则](' + LINK_URL + ')'

test('assistant reply renders a safe link and ignores raw html', () => {
  const ReplyMarkdown = require('./reply-markdown')
  const node = paint(ReplyMarkdown, '# 标题\n' + SCRIPT_TEXT + ' ' + PAGE_TEXT + ' **射程** `150`')
  const link = walk(node).find(function (item) {
    return item.tagName === 'A'
  })
  assert.ok(link)
  assert.equal(link.attrs.href, LINK_URL)
  assert.equal(link.textContent, '规则')
  assert.equal(walk(node).some(function (item) {
    return item.tagName === 'SCRIPT'
  }), false)
  assert.ok(plainText(node).includes(SCRIPT_TEXT))
  assert.ok(walk(node).some(function (item) {
    return item.tagName === 'STRONG' && item.textContent === '射程'
  }))
  assert.ok(walk(node).some(function (item) {
    return item.tagName === 'CODE' && item.textContent === '150'
  }))
  assert.ok(walk(node).some(function (item) {
    return item.className === 'reply-heading' && plainText(item).includes('标题')
  }))
})

test('javascript and bare unsafe schemes are not anchors', () => {
  const ReplyMarkdown = require('./reply-markdown')
  const node = paint(ReplyMarkdown, JS_LINK + ' data:text/html,hi')
  assert.equal(walk(node).some(function (item) {
    return item.tagName === 'A'
  }), false)
  assert.ok(plainText(node).includes('点我'))
  assert.equal(plainText(node).includes('javascript:'), false)
})

test('balanced brackets stay inside the address', () => {
  const ReplyMarkdown = require('./reply-markdown')
  const wiki = 'https://en.wikipedia.org/wiki/Markdown_(disambiguation)'
  const marked = paint(ReplyMarkdown, '见 [消歧义](' + wiki + ')')
  const bare = paint(ReplyMarkdown, '见 ' + wiki + '。')
  const ipv6 = paint(ReplyMarkdown, '见 http://[2001:db8::1]')
  const extra = paint(ReplyMarkdown, '见 https://example.com/a)。')
  assert.equal(firstLink(marked).attrs.href, wiki)
  assert.equal(firstLink(marked).textContent, '消歧义')
  assert.equal(firstLink(bare).attrs.href, wiki)
  assert.equal(firstLink(bare).textContent, wiki)
  assert.ok(plainText(bare).endsWith('。'))
  assert.equal(firstLink(ipv6).attrs.href, 'http://[2001:db8::1]/')
  assert.equal(firstLink(ipv6).textContent, 'http://[2001:db8::1]')
  assert.equal(firstLink(extra).attrs.href, 'https://example.com/a')
  assert.ok(plainText(extra).endsWith(')。'))
})

test('a bare https address is clickable and keeps trailing punctuation', () => {
  const ReplyMarkdown = require('./reply-markdown')
  const node = paint(ReplyMarkdown, '看 ' + LINK_URL + '。')
  const link = walk(node).find(function (item) {
    return item.tagName === 'A'
  })
  assert.equal(link.attrs.href, LINK_URL)
  assert.equal(link.textContent, LINK_URL)
  assert.ok(plainText(node).endsWith('。'))
})

test('user text stays literal while assistant text becomes markdown', () => {
  global.document = new FakeDocument()
  const ChatDom = require('./chat-dom')
  const container = document.createElement('div')
  const typing = document.createElement('div')
  const dom = ChatDom.bind({
    messagesContainer: container,
    typingIndicator: typing,
    greetingMessage: document.createElement('div'),
    chatHistory: document.createElement('div'),
  })
  const userNode = dom.appendMessage('user', USER_MARKDOWN, false, false)
  const assistantNode = dom.appendMessage('assistant', PAGE_TEXT, false, false)
  assert.equal(userNode.textContent, USER_MARKDOWN)
  assert.equal(userNode.children.length, 0)
  const link = walk(assistantNode).find(function (item) {
    return item.tagName === 'A'
  })
  assert.equal(link.attrs.href, LINK_URL)
})

test('streaming updates refill markdown instead of writing raw text', () => {
  const ask = fs.readFileSync(path.join(PAGE_DIR, 'ask-stream.js'), 'utf8')
  const html = fs.readFileSync(path.join(PAGE_DIR, 'index.html'), 'utf8')
  const renderer = fs.readFileSync(path.join(PAGE_DIR, 'reply-markdown.js'), 'utf8')
  assert.match(ask, /dom\.fillMessage\(streamNode, text\)/)
  assert.equal(ask.includes('streamNode.textContent'), false)
  assert.match(html, /src="reply-markdown\.js"/)
  assert.equal(renderer.includes('innerHTML'), false)
})

function firstLink(node) {
  return walk(node).find(function (item) {
    return item.tagName === 'A'
  })
}

function paint(ReplyMarkdown, text) {
  const doc = new FakeDocument()
  const node = doc.createElement('div')
  ReplyMarkdown.fill(node, text)
  return node
}

function walk(node, found) {
  const list = found || []
  list.push(node)
  ;(node.children || []).forEach(function (child) {
    walk(child, list)
  })
  return list
}

function plainText(node) {
  return walk(node).map(function (item) {
    return item.textContent || ''
  }).join('')
}

function FakeDocument() {}

FakeDocument.prototype.createElement = function (tag) {
  return new FakeNode(tag, this)
}

function FakeNode(tag, doc) {
  this.tagName = String(tag).toUpperCase()
  this.className = ''
  this.textContent = ''
  this.children = []
  this.attrs = {}
  this.ownerDocument = doc
  this.parentNode = null
}

FakeNode.prototype.setAttribute = function (name, value) {
  this.attrs[name] = value
}

FakeNode.prototype.append = function () {
  const self = this
  Array.from(arguments).forEach(function (child) {
    child.parentNode = self
    self.children.push(child)
  })
}

FakeNode.prototype.replaceChildren = function () {
  this.children = []
  this.append.apply(this, arguments)
}

FakeNode.prototype.querySelector = function (selector) {
  const found = this.querySelectorAll(selector)
  return found[0] || null
}

FakeNode.prototype.querySelectorAll = function (selector) {
  const className = selector.slice(1)
  return walk(this).filter(function (node) {
    if (!node.className) {
      return false
    }
    return node.className.split(' ').indexOf(className) >= 0
  })
}

FakeNode.prototype.insertBefore = function (node, before) {
  node.parentNode = this
  const index = this.children.indexOf(before)
  if (index < 0) {
    this.children.push(node)
    return
  }
  this.children.splice(index, 0, node)
}
