import { useEffect, useRef, useState } from "react";
import { ImagePlus, Images, Send, X } from "lucide-react";
import { notify } from "./ui";

const supported = [
  "image/png", "image/jpeg", "image/webp", "image/gif", "image/heic", "image/heif",
];
const states: Record<string, string> = {
  pending: "待处理",
  ready: "已就绪",
  converted: "已转换",
  failed: "读取失败",
  skipped_limit: "已超限",
  unsupported: "暂不支持",
};

export type Attachment = {
  mime_type?: string;
  size_bytes?: number;
  width?: number;
  height?: number;
  status: string;
};

function sizeLabel(size: number) {
  return size >= 1048576
    ? (size / 1048576).toFixed(1) + " MB"
    : Math.ceil(size / 1024) + " KB";
}

export function AttachmentBadges({ items }: { items?: Attachment[] }) {
  if (!Array.isArray(items) || !items.length) return null;
  return (
    <div className="attachment-badges">
      {items.map((item, i) => (
        <span key={i} className={"attachment " + (item.status === "failed" ? "orange" : "")}>
          <Images size={13} />
          图片 {i + 1}
          {item.mime_type && supported.includes(item.mime_type) && " · " + item.mime_type}
          {typeof item.size_bytes === "number" && " · " + sizeLabel(item.size_bytes)}
          {Number.isInteger(item.width) && Number.isInteger(item.height) && ` · ${item.width}×${item.height}`}
          {Object.hasOwn(states, item.status) && " · " + states[item.status]}
        </span>
      ))}
    </div>
  );
}

export function MediaSummary({ json }: { json?: string | null }) {
  if (!json) return null;
  try {
    const { items } = JSON.parse(json);
    if (!Array.isArray(items) || !items.length) return null;
    return (
      <div className="media-summary">
        <small>{items.length} 张图片</small>
        <AttachmentBadges items={items} />
      </div>
    );
  } catch {
    return null;
  }
}

function imageType(file: File) {
  if (file.type !== "") return file.type;
  const extension = /\.(heic|heif)$/i.exec(file.name)?.[1];
  return extension ? "image/" + extension.toLowerCase() : "";
}

export function checkImages(files: File[]) {
  if (files.length > 4) throw new Error("每条消息最多添加 4 张图片");
  for (const file of files) {
    if (!supported.includes(imageType(file))) throw new Error("请选择 PNG、JPEG、WebP、GIF 或 HEIC/HEIF 图片");
    if (!file.size || file.size > 5 * 1024 * 1024) throw new Error("图片不能为空，单张不能超过 5 MB");
  }
  if (files.reduce((size, file) => size + file.size, 0) > 12 * 1024 * 1024)
    throw new Error("图片总大小不能超过 12 MB");
}

export function imageInput(file: File) {
  return new Promise<{ data_base64: string; mime_type: string }>((resolve, reject) => {
    const reader = new FileReader();
    const mime = imageType(file);
    reader.onload = () => resolve({ data_base64: String(reader.result), mime_type: mime });
    reader.onerror = () => reject(new Error("图片读取失败，请重新选择"));
    // An untyped Blob yields an application/octet-stream URL that the simulator rejects.
    reader.readAsDataURL(file.type ? file : file.slice(0, file.size, mime));
  });
}

function Preview({ file, index, remove, busy }: {
  file: File; index: number; remove: () => void; busy: boolean;
}) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    const src = URL.createObjectURL(file);
    setUrl(src);
    return () => URL.revokeObjectURL(src);
  }, [file]);
  return (
    <div className="image-preview">
      {url && <img src={url} alt={`待发图片 ${index + 1}`} />}
      <small>{sizeLabel(file.size)}</small>
      <button type="button" aria-label={`移除图片 ${index + 1}`} disabled={busy} onClick={remove}>
        <X />
      </button>
    </div>
  );
}

export function ImageComposer({ busy, group, send, initialFiles = [] }: {
  busy: boolean; group: boolean; send: (text: string, files: File[]) => Promise<boolean>;
  initialFiles?: File[];
}) {
  const picker = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>(initialFiles);
  const [text, setText] = useState("");
  function add(incoming: File[]) {
    try {
      const next = [...files, ...incoming];
      checkImages(next);
      setFiles(next);
    } catch (error) {
      notify(error);
    }
  }

  async function submit() {
    if (busy || (!text.trim() && !files.length)) return;
    if (await send(text, files)) {
      setFiles([]);
      setText("");
    }
  }

  return (
    <form onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <div className="row presets">
        <input
          type="file"
          accept={[...supported, ".heic", ".heif"].join(",")}
          multiple
          hidden
          ref={picker}
          onChange={(e) => {
            add(Array.from(e.target.files || []));
            e.target.value = "";
          }}
        />
        <button type="button" disabled={busy || files.length === 4} onClick={() => picker.current?.click()}>
          <ImagePlus /> 添加图片
        </button>
        <small>支持粘贴 · 最多 4 张，每张 5 MB</small>
      </div>
      {files.length > 0 && (
        <div className="image-previews">
          {files.map((file, i) => (
            <Preview key={i} file={file} index={i} busy={busy}
              remove={() => setFiles(files.filter((_, index) => index !== i))} />
          ))}
        </div>
      )}
      <div className="row">
        <input
          value={text}
          disabled={busy}
          onChange={(e) => setText(e.target.value)}
          onPaste={(e) => {
            const images = Array.from(e.clipboardData.files).filter((file) => imageType(file).startsWith("image/"));
            if (images.length) {
              e.preventDefault();
              add(images);
            }
          }}
          placeholder={group ? "输入群聊消息，将自动 @ 我" : "输入消息或连续追问…"}
          maxLength={4000}
        />
        <button disabled={(!text.trim() && files.length === 0) || busy} className="primary">
          <Send size={15} /> 发送
        </button>
      </div>
    </form>
  );
}
