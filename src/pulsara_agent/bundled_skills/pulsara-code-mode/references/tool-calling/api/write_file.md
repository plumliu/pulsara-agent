# `tools.write_file(args)`

Create a new file at target:PATH without overwriting. Supply exactly one source. content writes UTF-8 text. tool_result_target takes a saved tool result's SESSION_ENTRY and exports its complete UTF-8 projection, including unread pages. NEXT, ordinary messages and standalone Cell messages are invalid result sources. image_target takes an image item's IMAGE_REF value and writes the exact saved bytes. Use .png for PNG, .jpg or .jpeg for JPEG, and .webp for WebP. Success reports the path and bytes written. If publication is uncertain, inspect the destination before retrying.

```ts
export type WriteFileArgs =
  | {
      content: string;
      target: PathTarget;
      tool_result_target?: never;
      image_target?: never;
    }
  | {
      target: PathTarget;
      tool_result_target: {
        entry_id: string;
        kind: "SESSION_ENTRY";
      };
      content?: never;
      image_target?: never;
    }
  | {
      image_target: {
        image_ref: `image:${string}`;
        kind: "IMAGE_REF";
      };
      target: PathTarget;
      content?: never;
      tool_result_target?: never;
    };

export interface PathTarget {
  kind: "PATH";
  path: string;
}
export interface WriteFileSuccess {
  target: PathTarget;
  meta: {
    status: "SUCCESS";
    bytes_written: number;
  };
  content: TextPart[];
}
export interface TextPart {
  type: "text";
  value: string;
}
export interface WriteFileFailure {
  target: PathTarget;
  meta: {
    status: "ERROR" | "CANCELLED";
  };
  content: TextPart[];
}

declare const tools: {
  write_file(args: WriteFileArgs): Promise<WriteFileSuccess>;
};
```
