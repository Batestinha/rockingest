FROM python@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79
ARG SOURCE_COMMIT
ARG SOURCE_TREE
LABEL org.opencontainers.image.revision=$SOURCE_COMMIT de.topomare.source.tree=$SOURCE_TREE
WORKDIR /app
COPY --chown=0:0 --chmod=0444 books.py staging.py intake.py matches.py guide_review.py manual.py unified_review.py serve.py ./
USER 62005:10001
CMD ["python","-B","serve.py"]
