// 客户端 id 生成：与服务端 ids.new_id 同形（prefix + 16 位 hex）。
export function rid(prefix) {
  const buf = new Uint8Array(8)
  crypto.getRandomValues(buf)
  const hex = Array.from(buf, b => b.toString(16).padStart(2, '0')).join('')
  return prefix + '_' + hex
}
