import { unstableSetRender } from "antd";
import { createRoot, type Root } from "react-dom/client";

// Ant Design 5 renders popups (modals, messages, wave effects) with the legacy
// React render API, which React 19 removed. Give it React 19's root API, as
// @ant-design/v5-patch-for-react-19 does, so those popups mount and unmount cleanly.
type Container = (Element | DocumentFragment) & { _reactRoot?: Root };
unstableSetRender((node, container) => {
  const target = container as Container;
  target._reactRoot ??= createRoot(target);
  const root = target._reactRoot;
  root.render(node);
  return async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
    root.unmount();
    delete target._reactRoot;
  };
});
