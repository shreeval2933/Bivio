-- pgvector powers semantic similarity for the AI matching engine (bivio-ai).
CREATE EXTENSION IF NOT EXISTS vector;

-- AlterTable
ALTER TABLE "match_scores" ADD COLUMN     "explanation" JSONB;

-- CreateTable
CREATE TABLE "ai_embeddings" (
    "id" UUID NOT NULL,
    "entity_type" VARCHAR(16) NOT NULL,
    "entity_id" UUID NOT NULL,
    "model" VARCHAR(100) NOT NULL,
    "content_hash" VARCHAR(64) NOT NULL,
    "embedding" vector NOT NULL,
    "updated_at" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "ai_embeddings_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "ai_jobs" (
    "id" UUID NOT NULL,
    "kind" VARCHAR(32) NOT NULL,
    "entity_id" UUID NOT NULL,
    "status" VARCHAR(16) NOT NULL DEFAULT 'PENDING',
    "attempts" SMALLINT NOT NULL DEFAULT 0,
    "run_after" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "locked_at" TIMESTAMP(3),
    "last_error" TEXT,
    "created_at" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "updated_at" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "ai_jobs_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "ai_usage" (
    "id" UUID NOT NULL,
    "feature" VARCHAR(48) NOT NULL,
    "provider" VARCHAR(24) NOT NULL,
    "model" VARCHAR(64) NOT NULL,
    "prompt_version" VARCHAR(64),
    "input_tokens" INTEGER NOT NULL DEFAULT 0,
    "output_tokens" INTEGER NOT NULL DEFAULT 0,
    "cost_usd" DECIMAL(12,6) NOT NULL DEFAULT 0,
    "latency_ms" INTEGER NOT NULL DEFAULT 0,
    "success" BOOLEAN NOT NULL,
    "cached" BOOLEAN NOT NULL DEFAULT false,
    "error_code" VARCHAR(64),
    "user_id" UUID,
    "created_at" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "ai_usage_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE UNIQUE INDEX "ai_embeddings_entity_type_entity_id_model_key" ON "ai_embeddings"("entity_type", "entity_id", "model");

-- CreateIndex
CREATE INDEX "ai_jobs_status_run_after_idx" ON "ai_jobs"("status", "run_after");

-- CreateIndex
CREATE INDEX "ai_usage_feature_created_at_idx" ON "ai_usage"("feature", "created_at");

-- At most one PENDING job per (kind, entity): repeated triggers collapse into one run.
CREATE UNIQUE INDEX "uq_ai_jobs_pending" ON "ai_jobs" ("kind", "entity_id") WHERE "status" = 'PENDING';
