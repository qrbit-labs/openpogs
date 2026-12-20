# Configuration file for the Sphinx documentation builder.
#
# This file only contains a selection of the most common options. For a full
# list see the documentation:
# http://www.sphinx-doc.org/en/master/config

# -- Path setup --------------------------------------------------------------

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # The repository: openpogs and tetra3
master_doc = 'index'

# -- Project information -----------------------------------------------------

project = 'OpenPOGS'
copyright = '2026 QRBIT; pypogs: 2019 the European Space Agency'
author = 'Nikolaos Karampitsos (QRBIT)'

# The full version, including alpha/beta/rc tags
release = ''  # No release yet, see CHANGELOG.md

# -- General configuration ---------------------------------------------------

# Add any Sphinx extension module names here, as strings. They can be
# extensions coming with Sphinx (named 'sphinx.ext.*') or your custom
# ones.
extensions = ['sphinx.ext.autodoc', 'sphinx.ext.napoleon']
autodoc_member_order = 'groupwise'

# Add any paths that contain templates here, relative to this directory.
templates_path = ['_templates']

# List of patterns, relative to source directory, that match files and
# directories to ignore when looking for source files.
# This pattern also affects html_static_path and html_extra_path.
exclude_patterns = ['_build', 'Thumbs.db', '.DS_Store']


# -- Options for HTML output -------------------------------------------------

# The theme to use for HTML and HTML Help pages.  See the documentation for
# a list of builtin themes.
#
# html_theme = 'alabaster'
html_theme = "sphinx_rtd_theme"
html_theme_options = {'navigation_depth': 3}
html_title = 'OpenPOGS documentation'

# Add any paths that contain custom static files (such as style sheets) here,
# relative to this directory. They are copied after the builtin static files,
# so a file named "default.css" will overwrite the builtin "default.css".
html_static_path = []


def _readme_image_paths(app, relative_path, parent_docname, content):
    """README.rst refers to its images as docs/media/... (from the repository root, for GitHub); here they are in
    media/, next to this file."""
    if relative_path.name == 'README.rst':
        content[0] = content[0].replace('docs/media/', 'media/')


def setup(app):
    app.connect('include-read', _readme_image_paths)  # Sphinx 7.2 and later
