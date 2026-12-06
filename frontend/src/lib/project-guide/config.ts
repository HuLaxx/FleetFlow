/**
 * Per-project settings for the project assistant. Everything else under
 * src/lib/project-guide and src/components/assistant is shared verbatim across
 * FleetFlow, GraphGuard and Sentinance.
 */
export const ASSISTANT_CONFIG = {
  homeProject: "fleetflow",
  projectName: "FleetFlow",
  ownerName: "Rahul Khanke",
  contactLine: "email rahulkhanke786@gmail.com or message him at linkedin.com/in/rahulkhanke.",
  theme: "fleetflow",
  launcherLabel: "Ask FleetFlow",
  eyebrow: "FleetFlow / Project guide",
  title: "Ask about FleetFlow",
  subtitle: "Answers come from the repo docs, with sources.",
  greeting:
    "Ask me about how FleetFlow works, what has been measured in CI, or about Rahul. I only answer from the project docs and his profile, and every answer links its sources.",
  placeholder: "Ask anything about FleetFlow…",
  suggestions: [
    "How does FleetFlow plan delivery routes?",
    "How do GPS events reach the live map?",
    "How does the Spark, dbt and Airflow lakehouse work?",
    "What is Rahul's experience and background?",
  ],
  /** Routes where the floating launcher would cover task UI. */
  hiddenPaths: ["/driver", "/intro"] as string[],
} as const;
