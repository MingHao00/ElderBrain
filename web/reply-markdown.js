(function (root, factory) {
  const api = factory()
  if (typeof module === 'object' && module.exports) {
    module.exports = api
  }
  if (root) {
    root.ReplyMarkdown = api
  }
}(typeof window === 'undefined' ? globalThis : window, function () {
  'use strict'

  const HEADING_LINE = /^(#{1,3}) (.+)$/
  const ITEM_LINE = /^- (.+)$/
  const ORDER_LINE = /^(\d{1,3})\. (.+)$/
  const FENCE_MARK = '```'
  const CODE_MARK = '`'
  const BOLD_MARK = '**'
  const LINK_MARK = '['
  const LINK_OPEN = '('
  const URL_START = /https?:\/\//i
  const URL_BODY = /^https?:\/\/[^\s<]+/i
  const ALWAYS_TRAILING = '。，、；：！？,.;:!?}>\'"'
  const CLOSING_BRACKETS = {')': '(', ']': '['}
  const ALLOWED_PROTOCOLS = ['http:', 'https:']
  const ITEM_MARKER = '• '
  const HEADING_CLASS = 'reply-heading'
  const ITEM_CLASS = 'reply-item'
  const CODE_CLASS = 'reply-code'
  const FENCE_CLASS = 'reply-fence'
  const LINE_CLASS = 'reply-line'

  function fill(node, text) {
    const doc = node.ownerDocument
    const children = blocks(text).map(function (block) {
      return paintBlock(doc, block)
    })
    node.replaceChildren.apply(node, children)
  }

  function blocks(text) {
    const lines = String(text || '').replace(/\r\n/g, '\n').split('\n')
    const found = []
    let index = 0
    while (index < lines.length) {
      const fence = takeFence(lines, index)
      if (fence) {
        found.push(fence.block)
        index = fence.next
        continue
      }
      found.push(lineBlock(lines[index]))
      index += 1
    }
    return found
  }

  function takeFence(lines, index) {
    if (!String(lines[index] || '').startsWith(FENCE_MARK)) {
      return null
    }
    const body = []
    let next = index + 1
    while (next < lines.length && !String(lines[next]).startsWith(FENCE_MARK)) {
      body.push(lines[next])
      next += 1
    }
    if (next < lines.length) {
      next += 1
    }
    return {block: {type: 'fence', text: body.join('\n')}, next: next}
  }

  function lineBlock(line) {
    const heading = HEADING_LINE.exec(line)
    if (heading) {
      return {type: 'heading', children: inlines(heading[2])}
    }
    const item = ITEM_LINE.exec(line)
    if (item) {
      return {type: 'item', marker: ITEM_MARKER, children: inlines(item[1])}
    }
    const order = ORDER_LINE.exec(line)
    if (order) {
      return {type: 'item', marker: order[1] + '. ', children: inlines(order[2])}
    }
    if (line === '') {
      return {type: 'break'}
    }
    return {type: 'line', children: inlines(line)}
  }

  function inlines(text) {
    const nodes = []
    let rest = text
    while (rest) {
      const next = nextInline(rest)
      if (!next || next.end <= next.start) {
        nodes.push({type: 'text', text: rest})
        break
      }
      if (next.start > 0) {
        nodes.push({type: 'text', text: rest.slice(0, next.start)})
      }
      nodes.push(next.node)
      rest = rest.slice(next.end)
    }
    return nodes
  }

  function nextInline(text) {
    return earliest([
      scan(text, CODE_MARK, takeCode),
      scan(text, BOLD_MARK, takeBold),
      scan(text, LINK_MARK, takeLink),
      scanUrl(text),
    ])
  }

  function earliest(items) {
    return items.reduce(function (best, item) {
      if (!item) {
        return best
      }
      if (!best || item.start < best.start) {
        return item
      }
      return best
    }, null)
  }

  function scan(text, mark, take) {
    let from = 0
    while (from < text.length) {
      const start = text.indexOf(mark, from)
      if (start < 0) {
        return null
      }
      const taken = take(text, start)
      if (taken && taken.length > 0) {
        return {start: start, end: start + taken.length, node: taken.node}
      }
      from = start + mark.length
    }
    return null
  }

  function scanUrl(text) {
    let from = 0
    while (from < text.length) {
      const match = URL_START.exec(text.slice(from))
      if (!match) {
        return null
      }
      const start = from + match.index
      const taken = takeUrl(text, start)
      if (taken && taken.length > 0) {
        return {start: start, end: start + taken.length, node: taken.node}
      }
      from = start + match[0].length
    }
    return null
  }

  function takeCode(text, start) {
    const match = /^`([^`\n]+)`/.exec(text.slice(start))
    if (!match) {
      return null
    }
    return {length: match[0].length, node: {type: 'code', text: match[1]}}
  }

  function takeBold(text, start) {
    const match = /^\*\*([^*\n]+)\*\*/.exec(text.slice(start))
    if (!match) {
      return null
    }
    return {length: match[0].length, node: {type: 'strong', text: match[1]}}
  }

  function takeLink(text, start) {
    const parsed = readLink(text.slice(start))
    if (!parsed) {
      return null
    }
    const href = safeHref(parsed.href)
    if (!href) {
      return {length: parsed.length, node: {type: 'text', text: parsed.label}}
    }
    return {length: parsed.length, node: {type: 'link', text: parsed.label, href: href}}
  }

  function readLink(text) {
    const labelEnd = text.indexOf(']')
    if (text.charAt(0) !== LINK_MARK || labelEnd <= 1) {
      return null
    }
    if (text.charAt(labelEnd + 1) !== LINK_OPEN) {
      return null
    }
    const label = text.slice(1, labelEnd)
    if (label.indexOf('\n') >= 0) {
      return null
    }
    const url = readDestination(text, labelEnd + 2)
    if (!url) {
      return null
    }
    return {label: label, href: url.href, length: url.end}
  }

  function readDestination(text, start) {
    let depth = 1
    let index = start
    while (index < text.length) {
      const char = text.charAt(index)
      if (char === ' ' || char === '\n' || char === '\t') {
        return null
      }
      if (char === LINK_OPEN) {
        depth += 1
      }
      if (char === ')') {
        depth -= 1
        if (depth === 0) {
          return closedDestination(text, start, index)
        }
      }
      index += 1
    }
    return null
  }

  function closedDestination(text, start, index) {
    const href = text.slice(start, index)
    if (!href) {
      return null
    }
    return {href: href, end: index + 1}
  }

  function takeUrl(text, start) {
    const match = URL_BODY.exec(text.slice(start))
    if (!match) {
      return null
    }
    const trimmed = trimUrl(match[0])
    const href = safeHref(trimmed.text)
    if (!href) {
      return null
    }
    return {
      length: trimmed.text.length,
      node: {type: 'link', text: trimmed.text, href: href},
    }
  }

  function trimUrl(raw) {
    let text = raw
    while (text && endsWithPunctuation(text)) {
      text = text.slice(0, -1)
    }
    return {text: text}
  }

  function endsWithPunctuation(text) {
    const last = text.charAt(text.length - 1)
    if (ALWAYS_TRAILING.indexOf(last) >= 0) {
      return true
    }
    const open = CLOSING_BRACKETS[last]
    if (!open) {
      return false
    }
    return countChar(text, last) > countChar(text, open)
  }

  function countChar(text, char) {
    let count = 0
    let index = 0
    while (index < text.length) {
      if (text.charAt(index) === char) {
        count += 1
      }
      index += 1
    }
    return count
  }

  function safeHref(raw) {
    try {
      const url = new URL(raw)
      if (ALLOWED_PROTOCOLS.indexOf(url.protocol) < 0) {
        return ''
      }
      return url.href
    } catch (error) {
      return ''
    }
  }

  function paintBlock(doc, block) {
    if (block.type === 'break') {
      return doc.createElement('br')
    }
    if (block.type === 'fence') {
      const pre = doc.createElement('pre')
      pre.className = FENCE_CLASS
      pre.textContent = block.text
      return pre
    }
    const node = doc.createElement('div')
    node.className = blockClass(block.type)
    if (block.marker) {
      node.append(textNode(doc, block.marker))
    }
    paintInlines(doc, node, block.children || [])
    return node
  }

  function blockClass(type) {
    if (type === 'heading') {
      return HEADING_CLASS
    }
    if (type === 'item') {
      return ITEM_CLASS
    }
    return LINE_CLASS
  }

  function paintInlines(doc, parent, nodes) {
    nodes.forEach(function (item) {
      parent.append(paintInline(doc, item))
    })
  }

  function paintInline(doc, item) {
    if (item.type === 'link') {
      const link = doc.createElement('a')
      link.textContent = item.text
      link.setAttribute('href', item.href)
      return link
    }
    if (item.type === 'strong') {
      const strong = doc.createElement('strong')
      strong.textContent = item.text
      return strong
    }
    if (item.type === 'code') {
      const code = doc.createElement('code')
      code.className = CODE_CLASS
      code.textContent = item.text
      return code
    }
    return textNode(doc, item.text)
  }

  function textNode(doc, text) {
    const span = doc.createElement('span')
    span.textContent = text
    return span
  }

  return {fill: fill}
}))
