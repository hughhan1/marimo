/* Copyright 2026 Marimo. All rights reserved. */

import * as z from "zod";
import { operations } from "./operations.ts";
import * as Protocol from "./protocol.ts";

const Idempotency = z.object({ idempotency_key: z.string().min(1) });
const NotebookId = z.object({ notebook_id: Protocol.NotebookId });

const ReadCatalogRequest = z.object({
  cursor: z.string().optional(),
  kinds: z.array(Protocol.ObjectKind).optional(),
});

const CatalogRead = z.object({
  events: z.array(Protocol.CatalogStreamEvent),
});

const ReadNotebookRequest = z.object({
  notebook_id: Protocol.NotebookId,
  cursor: z.string().optional(),
  kinds: z.array(Protocol.ObjectKind).optional(),
  run_id: Protocol.Run.shape.id.optional(),
});

const NotebookRead = z.object({
  events: z.array(Protocol.NotebookStreamEvent),
});

type ProblemSchema<T> = T extends readonly (infer P)[] ? P : never;

function problemsOf<const T extends Record<PropertyKey, readonly z.ZodType[]>>(
  byStatus: T,
): readonly ProblemSchema<T[keyof T]>[] {
  return Object.values(byStatus).flat() as ProblemSchema<T[keyof T]>[];
}

const commonProblems = [
  Protocol.InvalidRequestProblem,
  Protocol.ForbiddenProblem,
  Protocol.NotFoundProblem,
  Protocol.InternalProblem,
] as const;

/**
 * The host's tools by name: each one's flat arguments, its result (or `null`),
 * and the problems it can answer with.
 */
export const tools = {
  "catalog.read": {
    arguments: ReadCatalogRequest,
    result: CatalogRead,
    problems: commonProblems,
  },
  "notebook.read": {
    arguments: ReadNotebookRequest,
    result: NotebookRead,
    problems: commonProblems,
  },
  "notebook.create": {
    arguments: Idempotency.extend(Protocol.CreateNotebookRequest.shape),
    result: Protocol.Notebook,
    problems: problemsOf(operations["notebook.create"].problems),
  },
  "notebook.delete": {
    arguments: NotebookId.extend(Idempotency.shape),
    result: null,
    problems: problemsOf(operations["notebook.delete"].problems),
  },
  "notebook.update": {
    arguments: NotebookId.extend(Idempotency.shape).extend(
      Protocol.UpdateNotebookRequest.shape,
    ),
    result: Protocol.Notebook,
    problems: problemsOf(operations["notebook.update"].problems),
  },
  "notebook.edit": {
    arguments: NotebookId.extend(Idempotency.shape).extend(
      Protocol.EditRequest.shape,
    ),
    result: Protocol.EditResponse,
    problems: problemsOf(operations["notebook.edit"].problems),
  },
  "notebook.emit": {
    arguments: NotebookId.extend(Idempotency.shape).extend(
      Protocol.EmitRequest.shape,
    ),
    result: null,
    problems: problemsOf(operations["notebook.emit"].problems),
  },
  "notebook.open": {
    arguments: NotebookId.extend(Idempotency.shape),
    result: Protocol.OpenNotebookResponse,
    problems: problemsOf(operations["notebook.open"].problems),
  },
  "notebook.save": {
    arguments: NotebookId.extend(Idempotency.shape)
      .extend({ if_match: z.string().nullish() })
      .extend(Protocol.SaveRequest.shape),
    result: Protocol.EditResponse,
    problems: problemsOf(operations["notebook.save"].problems),
  },
  "runtime.start": {
    arguments: NotebookId.extend(Idempotency.shape).extend(
      Protocol.StartRuntimeRequest.shape,
    ),
    result: Protocol.Runtime,
    problems: problemsOf(operations["runtime.start"].problems),
  },
  "runtime.stop": {
    arguments: NotebookId.extend(Idempotency.shape),
    result: Protocol.Runtime,
    problems: problemsOf(operations["runtime.stop"].problems),
  },
  "runtime.restart": {
    arguments: NotebookId.extend(Idempotency.shape),
    result: Protocol.Runtime,
    problems: problemsOf(operations["runtime.restart"].problems),
  },
  "runtime.run": {
    arguments: NotebookId.extend(Idempotency.shape).extend(
      Protocol.RunRequest.shape,
    ),
    result: Protocol.Run,
    problems: problemsOf(operations["runtime.run"].problems),
  },
  "runtime.execute": {
    arguments: NotebookId.extend(Idempotency.shape).extend(
      Protocol.ExecuteRequest.shape,
    ),
    result: Protocol.Run,
    problems: problemsOf(operations["runtime.execute"].problems),
  },
  "runtime.interrupt": {
    arguments: NotebookId.extend(Idempotency.shape),
    result: Protocol.Runtime,
    problems: problemsOf(operations["runtime.interrupt"].problems),
  },
  "runtime.cancel": {
    arguments: NotebookId.extend({ run_id: Protocol.Run.shape.id }).extend(
      Idempotency.shape,
    ),
    result: Protocol.Run,
    problems: problemsOf(operations["runtime.cancel"].problems),
  },
  "input.reply": {
    arguments: NotebookId.extend({ input_id: Protocol.ItemId })
      .extend(Idempotency.shape)
      .extend(Protocol.InputReplyRequest.shape),
    result: Protocol.Input,
    problems: problemsOf(operations["input.reply"].problems),
  },
} as const;

export type ToolName = keyof typeof tools;
export type EventName = "catalog" | "notebook";
