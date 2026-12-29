// Tencent iLink Bot API. No local HTTP server and no user-controlled recipients.
import { createCipheriv, createDecipheriv, createHash, randomBytes, randomUUID } from 'node:crypto';

const origin = 'https://ilinkai.weixin.qq.com';
const cdn = 'https://novac2c.cdn.weixin.qq.com/c2c';
export const limit = 1024 ** 3;
export const documentLimit = 32 * 1024 ** 2;
const transferTimeout = 30 * 60 * 1000;
const tooLarge = () => new Notice('单个附件超过小 X 的 1 GiB 限制，请拆分后再传。');

// Only these errors may be shown to the peer. Never echo fetch errors, paths or credentials.
export class Notice extends Error {}

function trusted(value, media = false) {
  const url = new URL(value);
  const suffix = media ? '.cdn.weixin.qq.com' : '.weixin.qq.com';
  if (url.protocol !== 'https:' || url.port || url.username || url.password || !url.hostname.endsWith(suffix))
    throw new Notice('微信服务地址无效。');
  return url;
}

export async function bounded(body, max = documentLimit) {
  const chunks = [];
  let size = 0;
  for await (const chunk of body) {
    size += chunk.length;
    if (size > max) throw new Notice('数据超出本次操作的大小限制。');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

export function link(signal, request = fetch) {
  const options = ms => ({ signal: AbortSignal.any([signal, AbortSignal.timeout(ms)]), redirect: 'error' });
  async function call(method, data, account, base = origin) {
    const host = trusted(account?.baseurl || base).origin;
    const headers = { 'iLink-App-Id': 'bot', 'iLink-App-ClientVersion': String(0x030000) };
    if (data) {
      headers['Content-Type'] = 'application/json';
      headers.AuthorizationType = 'ilink_bot_token';
      headers['X-WECHAT-UIN'] = Buffer.from(String(randomBytes(4).readUInt32BE())).toString('base64');
    }
    if (account) {
      headers.Authorization = 'Bearer ' + account.token;
      data.base_info = { channel_version: '3.0.0', bot_agent: 'XiaoX/1.0' };
    }
    const response = await request(host + '/ilink/bot/' + method, {
      ...options(45000), headers, method: data ? 'POST' : 'GET', body: data && JSON.stringify(data),
    });
    if (!response.ok) throw Object.assign(Error('iLink HTTP'), { expired: response.status === 401 });
    // Some message IDs exceed Number.MAX_SAFE_INTEGER.
    const result = JSON.parse((await bounded(response.body, 4 * 1024 ** 2)).toString(),
      (name, value, context) => name === 'message_id' && typeof value === 'number' ? (context?.source ?? String(value)) : value);
    if (result.ret || result.errcode)
      throw Object.assign(Error('iLink API'), { expired: [result.errcode, result.ret].includes(-14) });
    return result;
  }
  async function send(account, context, item) {
    if (!context) throw new Notice('微信会话已失效，请重新发送消息。');
    await call('sendmessage', { msg: {
      from_user_id: '', to_user_id: account.owner, client_id: randomUUID(), message_type: 2,
      message_state: 2, context_token: context, item_list: [item],
    } }, account);
  }
  async function file(account, context, name, source, image = false) {
    const size = source.length;
    if (size > limit) throw tooLarge();
    if (!Number.isSafeInteger(size) || size <= 0) throw new Notice('文件为空或长度无效。');
    const key = randomBytes(16);
    const aeskey = key.toString('hex');
    const filekey = randomBytes(16).toString('hex');
    const encryptedSize = size + 16 - (size % 16);
    // iLink requires the plaintext digest before issuing the upload ticket.
    // Re-read the same authorized file descriptor instead of buffering a ZIP.
    const buffered = Buffer.isBuffer(source);
    const hash = createHash('md5');
    if (buffered) hash.update(source);
    else for await (const chunk of source.read()) hash.update(chunk);
    const digest = hash.digest('hex');
    const ticket = await call('getuploadurl', {
      filekey, aeskey, media_type: image ? 1 : 3, to_user_id: account.owner, no_need_thumb: true,
      rawsize: size, filesize: encryptedSize, rawfilemd5: digest,
    }, account);
    if (!ticket.upload_full_url && !ticket.upload_param) throw Error('No upload ticket');
    const url = trusted(ticket.upload_full_url || cdn + '/upload?encrypted_query_param='
      + encodeURIComponent(ticket.upload_param) + '&filekey=' + filekey, true);
    const cipher = createCipheriv('aes-128-ecb', key, null);
    async function* encrypted() {
      const check = createHash('md5');
      for await (const chunk of source.read()) {
        signal.throwIfAborted();
        check.update(chunk);
        const block = cipher.update(chunk);
        if (block.length) yield block;
      }
      if (check.digest('hex') !== digest) throw new Notice('上传期间原件已变化，请重新选择。');
      yield cipher.final();
    }
    const body = buffered ? Buffer.concat([cipher.update(source), cipher.final()]) : encrypted();
    const response = await request(url, { ...options(transferTimeout), method: 'POST', body, duplex: 'half',
      headers: { 'Content-Type': 'application/octet-stream', 'Content-Length': String(encryptedSize) } });
    const param = response.headers.get('x-encrypted-param');
    await response.body?.cancel();
    if (response.status === 413) throw new Notice('微信服务器拒收了该大小的文件，请拆分后重试。');
    if (response.status !== 200 || !param) throw Error('Upload failed');
    const media = { encrypt_query_param: param, aes_key: Buffer.from(aeskey).toString('base64'), encrypt_type: 1 };
    await send(account, context, image
      ? { type: 2, image_item: { media, mid_size: encryptedSize } }
      : { type: 4, file_item: { media, file_name: name, len: String(size) } });
  }
  async function* downloadChunks(item) {
    const source = item.type === 2 ? item.image_item : item.file_item;
    const expected = Number(source.len || 0);
    if (expected > limit) throw tooLarge();
    if (!Number.isSafeInteger(expected) || expected < 0) throw new Notice('附件长度无效。');
    const media = source.media;
    if (!media.full_url && !media.encrypt_query_param) throw Error('Missing download ticket');
    const url = trusted(media.full_url || cdn + '/download?encrypted_query_param='
      + encodeURIComponent(media.encrypt_query_param), true);
    let decipher;
    if (item.type !== 2 || source.aeskey || media.aes_key) {
      const raw = source.aeskey ? Buffer.from(source.aeskey, 'hex') : Buffer.from(media.aes_key, 'base64');
      const key = raw.length === 32 ? Buffer.from(raw.toString(), 'hex') : raw;
      decipher = createDecipheriv('aes-128-ecb', key, null);
    }
    const response = await request(url, options(transferTimeout));
    const wireLimit = decipher ? limit + 16 : limit;
    const declared = Number(response.headers.get('content-length') || 0);
    if (!response.ok || !response.body || declared > wireLimit) {
      await response.body?.cancel();
      if (declared > wireLimit) throw tooLarge();
      throw new Notice('微信附件下载失败，请重新发送文件。');
    }
    let wireSize = 0;
    let size = 0;
    for await (const chunk of response.body) {
      signal.throwIfAborted();
      wireSize += chunk.length;
      if (wireSize > wireLimit) throw tooLarge();
      const plain = decipher ? decipher.update(chunk) : chunk;
      size += plain.length;
      if (size > limit) throw tooLarge();
      if (plain.length) yield plain;
    }
    const last = decipher ? decipher.final() : Buffer.alloc(0);
    size += last.length;
    if (size > limit) throw tooLarge();
    if (!size || (expected && expected !== size)) throw new Notice('附件长度与原文件不一致，请重新发送。');
    if (last.length) yield last;
  }
  return {
    qr: () => call('get_bot_qrcode?bot_type=3', { local_token_list: [] }),
    poll: (code, host, pin) => call('get_qrcode_status?qrcode=' + encodeURIComponent(code)
      + (pin ? '&verify_code=' + encodeURIComponent(pin) : ''), undefined, undefined, host),
    updates: (account, cursor) => call('getupdates', { get_updates_buf: cursor }, account),
    text: (account, context, text) => send(account, context, { type: 1, text_item: { text: text.slice(0, 1900) } }),
    file, download: downloadChunks,
  };
}
