import {
  Alert,
  Button,
  Card,
  Collapse,
  Empty,
  Image,
  Input,
  List,
  Modal,
  Pagination,
  Progress,
  Radio,
  Space,
  Tag,
  Tooltip,
  Typography,
  Upload,
  message
} from "antd";
import type { UploadRequestOption } from "rc-upload/lib/interface";
import { Eye, FileUp, RefreshCw, Search, Trash2 } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import {
  apiUrl,
  type SourceDocument,
  type SourcePage,
  deleteDocument,
  fetchDocumentPagesPage,
  fetchDocuments,
  fetchDocumentsPage,
  uploadDocument
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";

const { Text } = Typography;
const documentAutoRefreshSeconds = 10;
const documentPageSize = 25;
const pagePreviewPageSize = 25;

interface RefreshOptions {
  silent?: boolean;
}

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

function latestRunStatus(document: SourceDocument): string {
  return document.ingestionRuns[0]?.status ?? "no run";
}

function documentProgress(document: SourceDocument): number {
  const status = latestRunStatus(document);
  if (status === "completed") {
    return 100;
  }
  if (status === "failed") {
    return 100;
  }
  if (status === "queued") {
    return 5;
  }
  if (status === "processing") {
    return Math.min(95, Math.max(20, 20 + Math.min(document.pageCount, 40) * 1.8));
  }
  return document.pageCount || document.candidateCount ? 100 : 0;
}

function progressStatus(document: SourceDocument): "normal" | "active" | "success" | "exception" {
  const status = latestRunStatus(document);
  if (status === "completed") {
    return "success";
  }
  if (status === "failed") {
    return "exception";
  }
  if (status === "queued" || status === "processing") {
    return "active";
  }
  return "normal";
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

function isDocumentActive(document: SourceDocument): boolean {
  return ["queued", "processing"].includes(latestRunStatus(document));
}

export function DocumentUpload(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [queueDocuments, setQueueDocuments] = useState<SourceDocument[]>([]);
  const [selectedDocument, setSelectedDocument] = useState<SourceDocument | null>(null);
  const [query, setQuery] = useState("");
  const [pages, setPages] = useState<SourcePage[]>([]);
  const [documentPage, setDocumentPage] = useState<PageState>({ current: 1, pageSize: documentPageSize, total: 0 });
  const [pagePreviewPage, setPagePreviewPage] = useState<PageState>({ current: 1, pageSize: pagePreviewPageSize, total: 0 });
  const [loading, setLoading] = useState(false);
  const [pageLoading, setPageLoading] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<SourceDocument | null>(null);
  const [deleteMode, setDeleteMode] = useState<"original_only" | "document_and_ingestion_data">("original_only");
  const [deleting, setDeleting] = useState(false);
  const [autoRefreshEnabled, setAutoRefreshEnabled] = useState(true);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

  const refresh = useCallback(async (options: RefreshOptions = {}) => {
    const silent = options.silent === true;
    if (!silent) {
      setLoading(true);
    }
    try {
      const [documentResult, activeQueue] = await Promise.all([
        fetchDocumentsPage({
          ...(query.trim() ? { q: query.trim() } : {}),
          limit: documentPage.pageSize,
          offset: (documentPage.current - 1) * documentPage.pageSize
        }),
        fetchDocuments({ runStatus: "active", limit: 200 })
      ]);
      const nextDocuments = documentResult.documents;
      setDocuments(documentResult.documents);
      setDocumentPage((current) => ({
        ...current,
        total: documentResult.pagination.total
      }));
      setQueueDocuments(activeQueue);
      setSelectedDocument((current) => (
        current ? nextDocuments.find((document) => document.id === current.id) ?? current : current
      ));
      if (selectedDocument?.id) {
        const pageResult = await fetchDocumentPagesPage(selectedDocument.id, {
          limit: pagePreviewPage.pageSize,
          offset: (pagePreviewPage.current - 1) * pagePreviewPage.pageSize
        });
        setPages(pageResult.pages);
        setPagePreviewPage((current) => ({ ...current, total: pageResult.pagination.total }));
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
  }, [documentPage.current, documentPage.pageSize, pagePreviewPage.current, pagePreviewPage.pageSize, query, selectedDocument?.id]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    setDocumentPage((current) => current.current === 1 ? current : { ...current, current: 1 });
  }, [query]);

  const autoRefreshPaused = loading || pageLoading;
  useAutoRefresh({
    enabled: active && autoRefreshEnabled,
    intervalMs: documentAutoRefreshSeconds * 1000,
    onRefresh: () => refresh({ silent: true }),
    paused: autoRefreshPaused
  });

  const loadPages = async (
    document: SourceDocument,
    page = 1,
    pageSize = pagePreviewPage.pageSize
  ) => {
    setSelectedDocument(document);
    setPageLoading(true);
    try {
      const pageResult = await fetchDocumentPagesPage(document.id, {
        limit: pageSize,
        offset: (page - 1) * pageSize
      });
      setPages(pageResult.pages);
      setPagePreviewPage({
        current: page,
        pageSize,
        total: pageResult.pagination.total
      });
      setLastUpdatedAt(new Date());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load document pages");
    } finally {
      setPageLoading(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) {
      return;
    }
    setDeleting(true);
    try {
      await deleteDocument({ documentId: deleteTarget.id, mode: deleteMode });
      message.success(deleteMode === "original_only" ? "Original file deleted" : "Document and ingestion data deleted");
      if (selectedDocument?.id === deleteTarget.id && deleteMode === "document_and_ingestion_data") {
        setSelectedDocument(null);
        setPages([]);
      }
      setDeleteTarget(null);
      await refresh();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not delete document");
    } finally {
      setDeleting(false);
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

  const overallQueueProgress = queueDocuments.length
    ? Math.round(queueDocuments.reduce((sum, document) => sum + documentProgress(document), 0) / queueDocuments.length)
    : 100;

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

      <Card
        title="Ingestion Queue"
        size="small"
        className="document-card"
        extra={<Tag>{queueDocuments.length} active</Tag>}
      >
        <Space direction="vertical" size="small" className="full-width">
          <Progress percent={overallQueueProgress} status={queueDocuments.length ? "active" : "success"} />
          {queueDocuments.length ? (
            <List
              size="small"
              dataSource={queueDocuments}
              renderItem={(document) => (
                <List.Item>
                  <Space direction="vertical" size={4} className="full-width">
                    <Space wrap>
                      <Text strong>{document.originalFilename}</Text>
                      <Tag>{latestRunStatus(document)}</Tag>
                      <Tag>{document.pageCount} pages</Tag>
                      <Tag>{document.candidateCount} candidates</Tag>
                    </Space>
                    <Progress
                      percent={Math.round(documentProgress(document))}
                      status={progressStatus(document)}
                      size="small"
                    />
                  </Space>
                </List.Item>
              )}
            />
          ) : (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No active ingestion runs" />
          )}
        </Space>
      </Card>

      {documents.length === 0 ? (
        <Empty description={documentPage.total ? "No guides match the current page" : "No guides uploaded yet"} />
      ) : (
        <List
          loading={loading}
          dataSource={documents}
          pagination={{
            current: documentPage.current,
            pageSize: documentPage.pageSize,
            total: documentPage.total,
            showSizeChanger: true,
            pageSizeOptions: [10, 25, 50, 100],
            onChange: (page, pageSize) => {
              setDocumentPage({ current: page, pageSize, total: documentPage.total });
            }
          }}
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
                    {!document.originalAvailable ? <Tag color="orange">Original deleted</Tag> : null}
                  </Space>
                  <Text type="secondary" copyable>
                    {document.id}
                  </Text>
                  <Text type="secondary">SHA-256: {document.sha256}</Text>
                  <Progress
                    percent={Math.round(documentProgress(document))}
                    status={progressStatus(document)}
                    size="small"
                  />
                  <Space wrap>
                    <Button size="small" icon={<Eye size={15} />} onClick={() => void loadPages(document)}>
                      View pages
                    </Button>
                    <Tooltip title={isDocumentActive(document) ? "Active ingestion runs must finish or be aborted before deletion" : undefined}>
                      <span>
                        <Button
                          size="small"
                          danger
                          icon={<Trash2 size={15} />}
                          disabled={isDocumentActive(document)}
                          onClick={() => {
                            setDeleteTarget(document);
                            setDeleteMode("original_only");
                          }}
                        >
                          Delete
                        </Button>
                      </span>
                    </Tooltip>
                  </Space>
                </Space>
              </Card>
            </List.Item>
          )}
        />
      )}

      {selectedDocument ? (
        <Card
          title={`Pages: ${selectedDocument.originalFilename}`}
          extra={<Tag>{pagePreviewPage.total} pages</Tag>}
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
          {pagePreviewPage.total > pagePreviewPage.pageSize ? (
            <Pagination
              className="list-pagination"
              current={pagePreviewPage.current}
              pageSize={pagePreviewPage.pageSize}
              total={pagePreviewPage.total}
              showSizeChanger
              pageSizeOptions={[10, 25, 50, 100]}
              onChange={(page, pageSize) => void loadPages(selectedDocument, page, pageSize)}
            />
          ) : null}
        </Card>
      ) : null}

      <Modal
        title={deleteTarget ? `Delete ${deleteTarget.originalFilename}` : "Delete document"}
        open={deleteTarget !== null}
        okText={deleteMode === "original_only" ? "Delete original" : "Delete document data"}
        okButtonProps={{ danger: true }}
        confirmLoading={deleting}
        onOk={() => void confirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      >
        <Space direction="vertical" size="middle" className="full-width">
          <Alert
            type="warning"
            showIcon
            message="Deletion is permanent for stored files."
          />
          <Radio.Group
            value={deleteMode}
            onChange={(event) => setDeleteMode(event.target.value as "original_only" | "document_and_ingestion_data")}
          >
            <Space direction="vertical" size="middle">
              <Radio value="original_only">
                <Space direction="vertical" size={0}>
                  <Text>Delete the original file</Text>
                  <Text type="secondary">Keep extracted pages, candidates, reviews, campaigns, and Codex proposals.</Text>
                </Space>
              </Radio>
              <Radio value="document_and_ingestion_data">
                <Space direction="vertical" size={0}>
                  <Text>Delete document and ingestion data</Text>
                  <Text type="secondary">Remove the source document, derived source data, runs, candidates, and review evidence.</Text>
                </Space>
              </Radio>
            </Space>
          </Radio.Group>
        </Space>
      </Modal>
    </Space>
  );
}
