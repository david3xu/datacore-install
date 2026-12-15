// Model Unix socket entries when the test runner forbids binding AF_UNIX.
// Keep realpath, metadata discovery, and all unmarked file types on the real filesystem.
const fs = require("node:fs");
const { lstatSync, readdirSync } = fs;

fs.lstatSync = (path, options) => {
  const entry = lstatSync(path, options);
  if (entry?.isFile() && fs.existsSync(path + ".fixture-socket")) {
    entry.isSocket = () => true;
  }
  return entry;
};

fs.readdirSync = (path, options) => {
  const error = process.env.TEST_DESKTOP_CONTEXT_ERROR;
  if (error && path === process.env.DOCKER_CONFIG + "/contexts/meta") {
    throw Object.assign(new Error(), { code: error });
  }
  return readdirSync(path, options);
};
