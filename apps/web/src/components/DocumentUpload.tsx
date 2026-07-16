import { Button, Card, Collapse, Empty, Image, Input, List, Space, Tag, Typography, Upload, message } from "antd";
import type { UploadRequestOption } from "rc-upload/lib/interface";
import { Eye, FileUp, RefreshCw, Search } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  apiUrl,
  type SourceDocument,
  type SourcePage,
  fetchDocumentPages,
  fetchDocuments,
  uploadDocument
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";

const { Text } = Typography;
const documentAutoRefreshSeconds = 10;

interface RefreshOptions {
  silent?: boolean;
}

function latestRunStatus(document: SourceDocument): string {
  return document.ingestionRuns[0]?.status ?? "no run";
}

function documentSearchText(document: SourceDocument): string {
  return [
    document.originalFilename,
    document.id,
    document.sha256,
    document.mediaType,
    document.sourceRights,
    document.status,
    latestRunStatus(document)
  ].join(" ").toLowerCase();
}

export function DocumentUpload(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [selectedDocument, setSelectedDocument] = useState<SourceDocument | null>(null);
  const [query, setQuery] = useState("");
  const [pages, setPages] = useState<SourcePage[]>([]);
  const [loading, setLoading] = useState(false);
  const [pageLoading, setPageLoading] = useState(false);
  const [autoRefreshEnabled, setAutoRefreshEnabled] = useState(true);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

  const refresh = useCallback(async (options: RefreshOptions = {}) => {
    const silent = options.silent === true;
    if (!silent) {
      setLoading(true);
    }
    try {
      const nextDocuments = await fetchDocuments();
      setDocuments(nextDocuments);
      setSelectedDocument((current) => (
        current ? nextDocuments.find((document) => document.id === current.id) ?? current : current
      ));
      if (selectedDocument?.id) {
        setPages(await fetchDocumentPages(selectedDocument.id));
      }
      setLastUpdatedAt(new Date());
    } catch (error) {
      if (!silent) {
        message.error(error instanceof Error ? error.message : "Could not load documents");
      }
    } finally {
      if (!silent) {
        setLoading(false);
      }
    }
  }, [selectedDocument?.id]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const autoRefreshPaused = loading || pageLoading;
  useAutoRefresh({
    enabled: active && autoRefreshEnabled,
    intervalMs: documentAutoRefreshSeconds * 1000,
    onRefresh: () => refresh({ silent: true }),
    paused: autoRefreshPaused
  });

  const loadPages = async (document: SourceDocument) => {
    setSelectedDocument(document);
    setPageLoading(true);
    try {
      setPages(await fetchDocumentPages(document.id));
      setLastUpdatedAt(new Date());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load document pages");
    } finally {
      setPageLoading(false);
    }
  };

  const customRequest = async (options: UploadRequestOption) => {
    const file = options.file;
    if (!(file instanceof File)) {
      options.onError?.(new Error("Expected browser File upload"));
      return;
    }

    try {
      await uploadDocument(file);
      options.onSuccess?.({});
      message.success("Document queued for ingestion");
      await refresh();
    } catch (error) {
      options.onError?.(error instanceof Error ? error : new Error("Upload failed"));
    }
  };

  const filteredDocuments = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) {
      return documents;
    }
    return documents.filter((document) => documentSearchText(document).includes(needle));
  }, [documents, query]);

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small">
        <Space wrap>
          <Upload customRequest={customRequest} showUploadList={false} accept=".pdf,image/*">
            <Button type="primary" icon={<FileUp size={16} />}>
              Upload guide
            </Button>
          </Upload>
          <Button icon={<RefreshCw size={16} />} onClick={() => void refresh()} loading={loading}>
            Refresh
          </Button>
          <AutoRefreshControl
            enabled={autoRefreshEnabled}
            intervalSeconds={documentAutoRefreshSeconds}
            lastUpdatedAt={lastUpdatedAt}
            onEnabledChange={setAutoRefreshEnabled}
            paused={autoRefreshPaused}
            pausedReason="loading"
          />
          <Input
            aria-label="Search guides"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search guides"
            prefix={<Search size={16} />}
            allowClear
            className="search-input"
          />
        </Space>
      </Card>

      {filteredDocuments.length === 0 ? (
        <Empty description={documents.length ? "No guides match the current search" : "No guides uploaded yet"} />
      ) : (
        <List
          loading={loading}
          dataSource={filteredDocuments}
          renderItem={(document) => (
            <List.Item>
              <Card className="document-card" size="small">
                <Space direction="vertical" size="small" className="full-width">
                  <Space wrap>
                    <Text strong>{document.originalFilename}</Text>
                    <Tag>{document.mediaType}</Tag>
                    <Tag color="blue">{document.sourceRights}</Tag>
                    <Tag>{latestRunStatus(document)}</Tag>
                    <Tag>{document.pageCount} pages</Tag>
                    <Tag>{document.candidateCount} candidates</Tag>
                  </Space>
                  <Text type="secondary" copyable>
                    {document.id}
                  </Text>
                  <Text type="secondary">SHA-256: {document.sha256}</Text>
                  <Button size="small" icon={<Eye size={15} />} onClick={() => void loadPages(document)}>
                    View pages
                  </Button>
                </Space>
              </Card>
            </List.Item>
          )}
        />
      )}

      {selectedDocument ? (
        <Card
          title={`Pages: ${selectedDocument.originalFilename}`}
          size="small"
          loading={pageLoading}
          className="document-card"
        >
          {pages.length === 0 ? (
            <Empty description="No extracted pages yet" />
          ) : (
            <Collapse
              items={pages.map((page) => ({
                key: page.id,
                label: (
                  <Space wrap>
                    <Text strong>Page {page.pageNumber}</Text>
                    <Tag>{page.artifact.parser ?? "unknown parser"}</Tag>
                    {page.artifact.mode ? <Tag>{page.artifact.mode}</Tag> : null}
                    {typeof page.artifact.confidence === "number" ? (
                      <Tag>{Math.round(page.artifact.confidence * 100)}% confidence</Tag>
                    ) : null}
                  </Space>
                ),
                children: (
                  <Space direction="vertical" className="full-width" size="small">
                    {page.imageUrl ? (
                      <Image
                        src={apiUrl(page.imageUrl)}
                        alt={`Page ${page.pageNumber}`}
                        className="page-preview"
                      />
                    ) : null}
                    {page.artifact.warnings?.length ? (
                      <Text type="warning">{page.artifact.warnings.join(" ")}</Text>
                    ) : null}
                    <pre className="payload-preview">{page.textPreview || "No text extracted"}</pre>
                  </Space>
                )
              }))}
            />
          )}
        </Card>
      ) : null}
    </Space>
  );
}
