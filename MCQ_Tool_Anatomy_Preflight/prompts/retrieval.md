# Query planning | v1
Inputs: immutable question_id, stem, ordered options, safe case context and question kind. No bank keys, historical answers or past explanations.
Return search variants for each decisive option, where applicable its contradiction, and prerequisite subclaims. Include plain-language descriptions and alternate terms as untrusted search hypotheses. Preserve negation, populations and qualifiers. Search over the whole book. Do not select an answer or emit medical facts as conclusions.
