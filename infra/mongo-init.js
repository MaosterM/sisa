// --- Target Database Selection ---
// mongo:7 entrypoint executes scripts against "test" unless switched explicitly.
db = db.getSiblingDB(process.env.MONGO_INITDB_DATABASE || "sisa");

// --- Helper: Idempotent Collection Creation ---
function ensureCollection(name, options) {
  if (!db.getCollectionNames().includes(name)) {
    if (options) {
      db.createCollection(name, options);
    } else {
      db.createCollection(name);
    }
  }
}

// --- 1. sales (MongoDB 7 Time-Series Collection) ---
ensureCollection("sales", {
  timeseries: {
    timeField: "ts",
    metaField: "meta",
    granularity: "hours"
  }
});
db.sales.createIndex(
  { "meta.chain_id": 1, "meta.outlet_id": 1, "meta.item_id": 1, ts: -1 },
  { name: "idx_sales_chain_outlet_item_ts" }
);
db.sales.createIndex(
  { "meta.chain_id": 1, business_date: 1 },
  { name: "idx_sales_chain_business_date" }
);

// --- 2. outlets ---
ensureCollection("outlets");
db.outlets.createIndex(
  { chain_id: 1, outlet_id: 1 },
  { unique: true, name: "uq_outlets_chain_outlet" }
);
db.outlets.createIndex(
  { chain_id: 1, is_active: 1, state: 1 },
  { name: "idx_outlets_chain_active_state" }
);

// --- 3. items ---
ensureCollection("items");
db.items.createIndex(
  { chain_id: 1, item_id: 1 },
  { unique: true, name: "uq_items_chain_item" }
);
db.items.createIndex(
  { chain_id: 1, sku_code: 1 },
  { unique: true, name: "uq_items_chain_sku" }
);
db.items.createIndex(
  { chain_id: 1, is_active: 1, station: 1 },
  { name: "idx_items_chain_active_station" }
);
db.items.createIndex(
  { chain_id: 1, pos_aliases: 1 },
  { name: "idx_items_chain_pos_aliases" }
);

// --- 4. forecasts ---
ensureCollection("forecasts");
db.forecasts.createIndex(
  { chain_id: 1, outlet_id: 1, target_date: 1, item_id: 1, run_date: 1 },
  { unique: true, name: "uq_forecasts_chain_outlet_target_item_run" }
);
db.forecasts.createIndex(
  { chain_id: 1, outlet_id: 1, target_date: 1, is_active: 1, station: 1, run_date: -1 },
  { name: "idx_forecasts_today_lookup" }
);
db.forecasts.createIndex(
  { expires_at: 1 },
  { expireAfterSeconds: 0, name: "ttl_forecasts_expires_at" }
);

// --- 5. prep_tasks (partialFilterExpression avoids compound sparse E11000 collision) ---
ensureCollection("prep_tasks");
db.prep_tasks.createIndex(
  { chain_id: 1, outlet_id: 1, business_date: 1, task_id: 1 },
  { unique: true, name: "uq_prep_tasks_chain_outlet_date_task" }
);
db.prep_tasks.createIndex(
  { chain_id: 1, outlet_id: 1, business_date: 1, idempotency_key: 1 },
  {
    unique: true,
    partialFilterExpression: { idempotency_key: { $type: "string" } },
    name: "uq_prep_tasks_idempotency_key"
  }
);
db.prep_tasks.createIndex(
  { expires_at: 1 },
  { expireAfterSeconds: 0, name: "ttl_prep_tasks_expires_at" }
);

// --- 6. waste_logs (partialFilterExpression avoids compound sparse E11000 collision) ---
ensureCollection("waste_logs");
db.waste_logs.createIndex(
  { chain_id: 1, outlet_id: 1, business_date: -1, logged_at: -1 },
  { name: "idx_waste_logs_outlet_feed" }
);
db.waste_logs.createIndex(
  { chain_id: 1, business_date: -1, item_id: 1 },
  { name: "idx_waste_logs_chain_item_date" }
);
db.waste_logs.createIndex(
  { chain_id: 1, idempotency_key: 1 },
  {
    unique: true,
    partialFilterExpression: { idempotency_key: { $type: "string" } },
    name: "uq_waste_logs_idempotency_key"
  }
);

// --- 7. model_versions ---
ensureCollection("model_versions");
db.model_versions.createIndex(
  { chain_id: 1, model_version_id: 1 },
  { unique: true, name: "uq_model_versions_chain_version" }
);
db.model_versions.createIndex(
  { chain_id: 1, status: 1, trained_at: -1 },
  { name: "idx_model_versions_chain_status_trained" }
);
db.model_versions.createIndex(
  { chain_id: 1, status: 1 },
  {
    unique: true,
    partialFilterExpression: { status: "champion" },
    name: "uq_model_versions_single_champion"
  }
);

// --- 8. ingestion_dedup ---
ensureCollection("ingestion_dedup");
db.ingestion_dedup.createIndex(
  { chain_id: 1, outlet_id: 1, key: 1 },
  { unique: true, name: "uq_ingestion_dedup_key" }
);
db.ingestion_dedup.createIndex(
  { expires_at: 1 },
  { expireAfterSeconds: 0, name: "ttl_ingestion_dedup_expires_at" }
);

// --- 9. ingestion_csv_ranges ---
ensureCollection("ingestion_csv_ranges");
db.ingestion_csv_ranges.createIndex(
  { chain_id: 1, outlet_id: 1, covered_start_date: 1, covered_end_date: 1 },
  { name: "idx_ingestion_csv_ranges_window" }
);
db.ingestion_csv_ranges.createIndex(
  { expires_at: 1 },
  { expireAfterSeconds: 0, name: "ttl_ingestion_csv_ranges_expires_at" }
);

// --- 10. job_runs ---
ensureCollection("job_runs");
db.job_runs.createIndex(
  { chain_id: 1, business_date: 1 },
  { unique: true, name: "uq_job_runs_chain_date" }
);

// --- 11. job_dlq ---
ensureCollection("job_dlq");
db.job_dlq.createIndex(
  { chain_id: 1, business_date: -1, failed_at: -1 },
  { name: "idx_job_dlq_chain_date_failed" }
);

// --- 12. users (sole PDPA-restricted store for staff full_name, email, password_hash) ---
ensureCollection("users");
db.users.createIndex(
  { chain_id: 1, user_id: 1 },
  { unique: true, name: "uq_users_chain_user" }
);
db.users.createIndex(
  { chain_id: 1, email: 1 },
  { unique: true, name: "uq_users_chain_email" }
);
db.users.createIndex(
  { email: 1 },
  { unique: true, name: "uq_users_email" }
);
db.users.createIndex(
  { chain_id: 1, role: 1, is_active: 1 },
  { name: "idx_users_chain_role_active" }
);

// --- 13. refresh_tokens (rotated SHA-256 refresh hashes & family reuse tracking) ---
ensureCollection("refresh_tokens");
db.refresh_tokens.createIndex(
  { chain_id: 1, token_hash: 1 },
  { unique: true, name: "uq_refresh_tokens_chain_hash" }
);
db.refresh_tokens.createIndex(
  { chain_id: 1, family_id: 1, revoked_at: 1 },
  { name: "idx_refresh_tokens_chain_family_revoked" }
);
db.refresh_tokens.createIndex(
  { expires_at: 1 },
  { expireAfterSeconds: 0, name: "ttl_refresh_tokens_expires_at" }
);

// --- 14. webhook_credentials (encrypted per-chain POS HMAC secrets) ---
ensureCollection("webhook_credentials");
db.webhook_credentials.createIndex(
  { chain_id: 1, key_id: 1 },
  { unique: true, name: "uq_webhook_credentials_chain_key" }
);
db.webhook_credentials.createIndex(
  { key_id: 1 },
  { unique: true, name: "uq_webhook_credentials_key" }
);
