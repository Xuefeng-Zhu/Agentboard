CREATE VECTOR INDEX `decision_embedding_idx` FOR (n:`Decision`) ON (n.`embedding`) OPTIONS {indexConfig: {`vector.default_search_expansion_factor`: 3.0,`vector.dimensions`: 256,`vector.hnsw.ef_construction`: 100,`vector.hnsw.m`: 16,`vector.quantization.type`: 'BINARY',`vector.similarity_function`: 'COSINE'}};
CREATE RANGE INDEX `task_status_idx` FOR (n:`Task`) ON (n.`status`);
CREATE CONSTRAINT `agent_name_unique` FOR (n:`Agent`) REQUIRE (n.`name`) IS UNIQUE;
CREATE CONSTRAINT `claim_file_unique` FOR ()-[r:`CLAIMS`]-() REQUIRE (r.`file_path`) IS UNIQUE;
CREATE CONSTRAINT `commit_sha_unique` FOR (n:`Commit`) REQUIRE (n.`sha`) IS UNIQUE;
CREATE CONSTRAINT `decision_id_unique` FOR (n:`Decision`) REQUIRE (n.`id`) IS UNIQUE;
CREATE CONSTRAINT `file_path_unique` FOR (n:`File`) REQUIRE (n.`path`) IS UNIQUE;
CREATE CONSTRAINT `task_id_unique` FOR (n:`Task`) REQUIRE (n.`id`) IS UNIQUE;
