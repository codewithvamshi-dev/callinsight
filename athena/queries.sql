-- ============================================================================
-- Athena queries over the curated prefix. These are the questions a contact
-- centre director actually asks, in the order they ask them.
--
-- Run them in the workgroup the stack created:
--   aws athena start-query-execution \
--     --work-group callinsight-dev-wg \
--     --query-string "$(sed -n '/-- Q1/,/;/p' athena/queries.sql)"
--
-- Every query filters on dt. Partition projection means a dt filter reads only
-- those prefixes; without one, Athena scans the whole bucket and the 1 GB
-- workgroup cutoff will stop you - which is the point of the cutoff.
-- ============================================================================

-- Q1. Why are customers calling this week, and is it changing?
-- The core dashboard question. Volume alone is noise; the week-over-week delta
-- is the signal a manager acts on.
WITH this_week AS (
  SELECT primary_category, COUNT(*) AS calls
  FROM call_analysis
  WHERE dt >= date_format(current_date - INTERVAL '7' DAY, '%Y-%m-%d')
  GROUP BY primary_category
),
last_week AS (
  SELECT primary_category, COUNT(*) AS calls
  FROM call_analysis
  WHERE dt >= date_format(current_date - INTERVAL '14' DAY, '%Y-%m-%d')
    AND dt <  date_format(current_date - INTERVAL '7' DAY, '%Y-%m-%d')
  GROUP BY primary_category
)
SELECT
  t.primary_category,
  t.calls                                   AS this_week,
  COALESCE(l.calls, 0)                      AS last_week,
  t.calls - COALESCE(l.calls, 0)            AS change,
  CASE WHEN COALESCE(l.calls, 0) = 0 THEN NULL
       ELSE ROUND(100.0 * (t.calls - l.calls) / l.calls, 1)
  END                                       AS change_pct
FROM this_week t
LEFT JOIN last_week l USING (primary_category)
ORDER BY t.calls DESC;


-- Q2. Which specific issues are driving the biggest category?
-- A manager cannot act on "billing is up 40%". They can act on "overdraft fee
-- disputes are up 40% and they are all on one product".
SELECT
  primary_subcategory,
  COUNT(*)                                        AS calls,
  ROUND(AVG(duration_seconds) / 60.0, 1)          AS avg_minutes,
  ROUND(100.0 * AVG(CASE WHEN first_contact_resolution THEN 1 ELSE 0 END), 1) AS fcr_pct,
  ROUND(100.0 * AVG(CASE WHEN complaint_expressed  THEN 1 ELSE 0 END), 1)     AS complaint_pct
FROM call_analysis
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
  AND primary_category = 'billing_and_fees'
GROUP BY primary_subcategory
ORDER BY calls DESC;


-- Q3. Where is handle time going?
-- Cost per issue type. Multiply avg_minutes by your loaded agent cost per
-- minute and you have the business case for fixing the top row.
SELECT
  primary_category,
  COUNT(*)                                    AS calls,
  ROUND(SUM(duration_seconds) / 3600.0, 1)    AS total_agent_hours,
  ROUND(AVG(duration_seconds) / 60.0, 1)      AS avg_minutes,
  ROUND(AVG(agent_talk_ratio), 2)             AS avg_agent_talk_ratio,
  ROUND(AVG(silence_seconds), 1)              AS avg_silence_seconds
FROM call_analysis
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
GROUP BY primary_category
ORDER BY total_agent_hours DESC;


-- Q4. Repeat callers: what are we failing to resolve first time?
-- The highest-value query here. A repeat contact is two calls paid for and one
-- unhappy customer.
SELECT
  primary_category,
  primary_subcategory,
  COUNT(*)                                                                    AS calls,
  SUM(CASE WHEN repeat_contact THEN 1 ELSE 0 END)                             AS repeat_calls,
  ROUND(100.0 * AVG(CASE WHEN repeat_contact THEN 1 ELSE 0 END), 1)           AS repeat_pct,
  ROUND(100.0 * AVG(CASE WHEN first_contact_resolution THEN 1 ELSE 0 END), 1)  AS fcr_pct
FROM call_analysis
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
GROUP BY primary_category, primary_subcategory
HAVING COUNT(*) >= 10
ORDER BY repeat_pct DESC
LIMIT 25;


-- Q5. The compliance queue. Regulatory flags by type and week.
-- Several of these start a clock, so the useful view is "what landed, when",
-- not a monthly total.
SELECT
  dt,
  flag,
  COUNT(*) AS calls
FROM call_analysis
CROSS JOIN UNNEST(compliance_flags) AS t (flag)
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
  AND flag <> 'none'
GROUP BY dt, flag
ORDER BY dt DESC, calls DESC;


-- Q6. Agent coaching view: who needs support, on what.
-- Deliberately not a leaderboard. Low empathy on fraud calls is a training
-- need; low FCR on mortgage escrow calls is a knowledge-base gap.
SELECT
  agent_id,
  COUNT(*)                                                                   AS calls,
  ROUND(AVG(empathy_score), 2)                                               AS avg_empathy,
  ROUND(AVG(resolution_clarity_score), 2)                                    AS avg_clarity,
  ROUND(100.0 * AVG(CASE WHEN first_contact_resolution THEN 1 ELSE 0 END), 1) AS fcr_pct,
  ROUND(100.0 * AVG(CASE WHEN escalation_requested THEN 1 ELSE 0 END), 1)     AS escalation_pct,
  ROUND(100.0 * AVG(CASE WHEN identity_verified THEN 1 ELSE 0 END), 1)        AS verification_pct,
  ROUND(AVG(duration_seconds) / 60.0, 1)                                     AS avg_minutes
FROM call_analysis
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
GROUP BY agent_id
HAVING COUNT(*) >= 20
ORDER BY fcr_pct ASC;


-- Q7. Is the AI any good? Model quality and spend.
-- Track this every week. A rising needs_review_pct or a falling confidence
-- means the prompt, the taxonomy or the call mix has drifted.
SELECT
  prompt_version,
  model_id,
  COUNT(*)                                                                AS calls,
  ROUND(AVG(confidence), 3)                                               AS avg_confidence,
  ROUND(100.0 * AVG(CASE WHEN needs_human_review THEN 1 ELSE 0 END), 1)   AS needs_review_pct,
  ROUND(100.0 * AVG(CASE WHEN review_state = 'edited' THEN 1 ELSE 0 END), 1) AS human_edited_pct,
  ROUND(100.0 * AVG(CASE WHEN escalated_to_stronger_model THEN 1 ELSE 0 END), 1) AS escalated_pct,
  SUM(input_tokens)                                                       AS input_tokens,
  SUM(output_tokens)                                                      AS output_tokens,
  ROUND(AVG(llm_latency_ms))                                              AS avg_llm_ms,
  ROUND(100.0 * AVG(CASE WHEN transcript_quality IN ('poor','unusable') THEN 1 ELSE 0 END), 1) AS poor_audio_pct
FROM call_analysis
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
GROUP BY prompt_version, model_id
ORDER BY calls DESC;


-- Q8. The taxonomy evolution query. Run it monthly.
-- Everything the model could not place. Cluster these summaries by hand (or
-- with embeddings) and promote the recurring ones to real categories.
SELECT
  dt,
  call_id,
  reason_for_call,
  summary,
  confidence
FROM call_analysis
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
  AND (primary_category = 'other' OR primary_subcategory = 'other_unmapped')
ORDER BY dt DESC
LIMIT 200;


-- Q9. Emerging issue detector. Run hourly; alert on anything it returns.
-- This is how you find a payment outage from call transcripts twenty minutes
-- before the status page catches up.
WITH hourly AS (
  SELECT
    primary_subcategory,
    date_trunc('hour', from_iso8601_timestamp(started_at)) AS hr,
    COUNT(*) AS calls
  FROM call_analysis
  WHERE dt >= date_format(current_date - INTERVAL '14' DAY, '%Y-%m-%d')
  GROUP BY 1, 2
),
baseline AS (
  SELECT primary_subcategory,
         AVG(calls) AS mean_calls,
         STDDEV_POP(calls) AS sd_calls
  FROM hourly
  WHERE hr < current_timestamp - INTERVAL '2' HOUR
  GROUP BY 1
)
SELECT h.primary_subcategory, h.hr, h.calls,
       ROUND(b.mean_calls, 1) AS typical_calls,
       ROUND((h.calls - b.mean_calls) / NULLIF(b.sd_calls, 0), 2) AS z_score
FROM hourly h
JOIN baseline b USING (primary_subcategory)
WHERE h.hr >= current_timestamp - INTERVAL '3' HOUR
  AND b.sd_calls > 0
  AND (h.calls - b.mean_calls) / b.sd_calls > 3
ORDER BY z_score DESC;


-- Q10. Products most associated with negative sentiment.
SELECT
  product,
  COUNT(*) AS calls,
  ROUND(100.0 * AVG(CASE WHEN sentiment IN ('negative','very_negative') THEN 1 ELSE 0 END), 1) AS negative_pct,
  ROUND(100.0 * AVG(CASE WHEN complaint_expressed THEN 1 ELSE 0 END), 1) AS complaint_pct
FROM call_analysis
CROSS JOIN UNNEST(products) AS t (product)
WHERE dt >= date_format(current_date - INTERVAL '30' DAY, '%Y-%m-%d')
GROUP BY product
HAVING COUNT(*) >= 10
ORDER BY negative_pct DESC;
