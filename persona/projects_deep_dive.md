# Projects Deep Dive

## Aide-memoire
- **Problem:** Collaborative web editors often suffer from high layout shift, slow persistence, and fragmented AI integration during real-time multi-user sessions.
- **Architecture:** Built with Next.js (App Router), TypeScript, Tailwind CSS, Editor.js, Liveblocks for multi-user state synchronization, Clerk for authentication, Firebase Firestore (configured with 250ms debounced autosave intervals), Gemini AI for inline content assistance, and Razorpay for Pro tier subscriptions.
- **Impact:** Achieved a 0.035 Cumulative Layout Shift (CLS) score with sub-second collaborative state sync and zero data loss during concurrent editing.
- **Links:** [GitHub](https://github.com/NM3806/AM-framer) | [Live](https://aide-memoire-nm3806.vercel.app)

## Distributed Job Queue System (DJQS)
- **Problem:** Synchronous HTTP handlers bottleneck and drop incoming requests under burst traffic when executing heavy background tasks such as sentiment analysis and smart contract synchronization.
- **Architecture:** Event-driven architecture built with Node.js, Express.js, and TypeScript decoupling API ingestion from asynchronous worker pipelines via Redis queues and PostgreSQL/Prisma persistence, complete with exponential backoff retries and a React/Framer Motion telemetry dashboard. (Implemented the `AI_SENTIMENT_ANALYSIS` and `SMART_CONTRACT_SYNC` job handlers and React UI controls.)
- **Impact:** Verified via k6 load testing to process 2,989 concurrent jobs with 0 dropped requests and an 11.3ms p95 ingestion latency.
- **Links:** [GitHub](https://github.com/NM3806/Distributed-Job-Queue-System) | [Live](https://djqs-dashbo.vercel.app/)

## Chat With Your Notes (RAG)
- **Problem:** Searching across large collections of multi-PDF academic notes manually is slow and prone to hallucinated answers without verifiable source grounding.
- **Architecture:** Python and Streamlit retrieval-augmented generation pipeline utilizing local embeddings (`BAAI/bge-small-en-v1.5` via `fastembed`), NumPy cosine-similarity vector search, `pypdf` chunking, and Groq LLM inference.
- **Impact:** Delivers low-latency, locally embedded semantic search over multi-PDF repositories with inline page-level citations.
- **Links:** [GitHub](https://github.com/NM3806/ChatWithNotes) | [Live](https://chat-with-notes-nm3806.streamlit.app/)

## Privacy Audit of Federated EEG Emotion Decoding (B.Tech Major Project)
- **Problem:** Federated learning on physiological EEG signals is assumed to preserve privacy, yet shared gradient updates remain vulnerable to subject re-identification attacks.
- **Architecture:** Implemented a PyTorch and EEGNet federated training pipeline comparing FedAvg and FedBS across the DEAP dataset (`FL-Cuda` / `major-project-deap`), paired with gradient-inversion/membership inference evaluation and client-level Differential Privacy (DP) noise injection.
- **Impact:** Demonstrated subject re-identification attack accuracy of 72.22%–93.61% under standard federated aggregation and reduced attack success to 9.72% using client-level differential privacy.
- **Links:** [GitHub](https://github.com/NM3806/FL-Cuda/tree/major-project-deap)

## SOLMate
- **Problem:** Managing multiple Solana SPL tokens across wallets requires fragmented CLI commands or sluggish dApp interfaces.
- **Architecture:** Next.js, TypeScript, Tailwind CSS, Solana Web3.js, Phantom Wallet adapter, and PostgreSQL for transaction indexing and metadata caching.
- **Impact:** Sustained 20 transactions/sec with a 100% success rate (~460ms average latency) and achieved Lighthouse scores of 98 Performance and 100 SEO.
- **Links:** [GitHub](https://github.com/NM3806/SOLMate) | [Live](https://solmate-nm3806.vercel.app)