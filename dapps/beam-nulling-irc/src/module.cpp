// SPDX-License-Identifier: BSD-3-Clause-Clear
// Pure C ABI v1 query trampoline for Class-A Beam Nulling & IRC CPU dApp.
// Keep this TU minimal: no threads, no I/O, no heap allocation on query.

#include "ocudu/dapp/abi/v1/module.h"

ocudu_dapp_status_v1 populate_beam_nulling_irc_cpu_module(const ocudu_dapp_host_info_v1* host,
                                                          ocudu_dapp_module_v1*          output) noexcept;

extern "C" OCUDU_DAPP_EXPORT_V1 ocudu_dapp_status_v1 ocudu_dapp_query_v1(const ocudu_dapp_host_info_v1* host,
                                                                         ocudu_dapp_module_v1*          output)
{
  return populate_beam_nulling_irc_cpu_module(host, output);
}
